"""coldstart: kit_verify's stat record names the file system, not the device number, and does so without executing any kit file.

kit_verify checks every kit file against KIT-FILES.json. Anything it loaded from the kit before that loop (verdicts.py was the first
version's device_token) would run unchecked and could make it report a clean kit, so the token code is a stdlib-only copy here;
these tests hold the copy to the same answers as ui-runtime-inputs/verdicts.py and check that nothing is loaded from the kit.
"""

from __future__ import annotations

import ast
import importlib.util
import inspect
import os
import tempfile
import textwrap
import types
import unittest
from collections.abc import Callable, Mapping
from pathlib import Path
from types import ModuleType
from unittest import mock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]


def load(name: str, path: Path, home: str | None = None) -> ModuleType:
    env = {"FROSTLINE_HOME": home} if home else {}
    with mock.patch.dict(os.environ, env):
        spec = importlib.util.spec_from_file_location(name, path)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


def normalised(function: Callable[..., object]) -> str:
    """the function's code with docstring, annotations and comments removed: what the two copies must agree on"""
    tree = ast.parse(textwrap.dedent(inspect.getsource(function)))

    class Strip(ast.NodeTransformer):
        def visit_FunctionDef(self, node: ast.FunctionDef) -> ast.FunctionDef:
            node.name = "f"
            node.returns = None
            for arg in node.args.args + node.args.kwonlyargs:
                arg.annotation = None
            if (
                node.body
                and isinstance(node.body[0], ast.Expr)
                and isinstance(node.body[0].value, ast.Constant)
            ):
                node.body = node.body[1:]
            self.generic_visit(node)
            return node

        def visit_AnnAssign(self, node: ast.AnnAssign) -> ast.AST:
            self.generic_visit(node)
            value = node.value if node.value is not None else ast.Constant(value=None)
            return ast.Assign(targets=[node.target], value=value, lineno=node.lineno)

    return ast.dump(ast.fix_missing_locations(Strip().visit(tree)))


kit_verify = load("kv_token_kit_verify", ROOT / "canon/stack/tools/kit_verify.py")
verdicts = load("kv_token_verdicts", ROOT / "runtime/ui-runtime-inputs/verdicts.py")


class KitVerifyDeviceTokenTests(unittest.TestCase):
    def setUp(self) -> None:
        for module in (kit_verify, verdicts):
            module._TOKENS.clear()
            self.addCleanup(module._TOKENS.clear)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def token(
        self, module: ModuleType, dev: int, case: Mapping[str, str | int] | None = None
    ) -> object:
        case = case or {}
        kind, fsid = str(case.get("kind", "ext4")), int(case.get("fsid", 0xABC))
        stat_dev = int(case["stat_dev"]) if "stat_dev" in case else dev
        module._TOKENS.clear()
        table = {(os.major(dev), os.minor(dev)): (self.tmp.name, kind)}
        with (
            mock.patch.object(module, "_mount_points", return_value=table),
            mock.patch.object(
                module.os,
                "stat",
                return_value=types.SimpleNamespace(st_dev=stat_dev),
            ),
            mock.patch.object(
                module.os, "statvfs", return_value=types.SimpleNamespace(f_fsid=fsid)
            ),
        ):
            return module.device_token(dev)

    def test_same_file_system_keeps_its_token_when_the_device_number_changes(
        self,
    ) -> None:
        sda1, sdb1 = os.makedev(8, 1), os.makedev(8, 17)
        self.assertEqual(self.token(kit_verify, sda1), self.token(kit_verify, sdb1))
        self.assertEqual(self.token(kit_verify, sda1), "ext4:abc")

    def test_another_file_system_has_another_token(self) -> None:
        dev = os.makedev(8, 1)
        self.assertNotEqual(
            self.token(kit_verify, dev, {"fsid": 1}),
            self.token(kit_verify, dev, {"fsid": 2}),
        )

    def test_the_constants_are_the_same(self) -> None:
        self.assertEqual(kit_verify.STABLE_FSID, verdicts.STABLE_FSID)
        self.assertEqual(kit_verify.TOKEN_TTL_S, verdicts.TOKEN_TTL_S)

    def test_the_code_is_the_same_apart_from_docstrings_annotations_and_comments(
        self,
    ) -> None:
        self.assertEqual(
            normalised(kit_verify._mount_points), normalised(verdicts._mount_points)
        )
        self.assertEqual(
            normalised(kit_verify.device_token), normalised(verdicts.device_token)
        )

    def test_the_normaliser_sees_a_difference(self) -> None:
        def one(dev: int) -> int:
            """doc"""
            return dev + 1

        def two(dev: int) -> int:
            return dev + 2

        def three(dev: str) -> int:  # annotations and the docstring do not count
            """other doc"""
            return dev + 1  # ty: ignore[unsupported-operator]

        self.assertNotEqual(normalised(one), normalised(two))
        self.assertEqual(normalised(one), normalised(three))

    def test_the_copy_answers_as_verdicts_does(self) -> None:
        dev = os.makedev(8, 17)
        cases = [
            {},
            {"kind": "btrfs"},
            {"kind": "f2fs", "fsid": 7},
            {"kind": "xfs"},
            {"kind": "tmpfs"},
            {"kind": "zfs"},
            {"fsid": 0},
            {"stat_dev": os.makedev(8, 33)},
        ]
        for case in cases:
            self.assertEqual(
                self.token(kit_verify, dev, case),
                self.token(verdicts, dev, case),
                case,
            )

    def test_the_copy_parses_mountinfo_as_verdicts_does(self) -> None:
        line = "36 35 8:17 / /mnt/with\\040space rw,relatime shared:1 - ext4 /dev/sdb1 rw\n"
        for module in (kit_verify, verdicts):
            with mock.patch("builtins.open", mock.mock_open(read_data=line)):
                self.assertEqual(
                    module._mount_points()[(8, 17)], ("/mnt/with space", "ext4")
                )

    def test_the_token_is_resolved_again_after_the_ttl(self) -> None:
        dev = os.makedev(8, 1)
        clock = [100.0]
        table = {(os.major(dev), os.minor(dev)): (self.tmp.name, "ext4")}
        with (
            mock.patch.object(kit_verify.time, "monotonic", lambda: clock[0]),
            mock.patch.object(kit_verify, "_mount_points", return_value=table),
            mock.patch.object(
                kit_verify.os, "stat", return_value=types.SimpleNamespace(st_dev=dev)
            ),
        ):
            with mock.patch.object(
                kit_verify.os, "statvfs", return_value=types.SimpleNamespace(f_fsid=1)
            ):
                first = kit_verify.device_token(dev)
            with mock.patch.object(
                kit_verify.os, "statvfs", return_value=types.SimpleNamespace(f_fsid=2)
            ):
                self.assertEqual(kit_verify.device_token(dev), first)
                clock[0] += kit_verify.TOKEN_TTL_S + 1
                self.assertNotEqual(kit_verify.device_token(dev), first)

    def test_the_fingerprint_names_the_file_system_not_the_device(self) -> None:
        f = Path(self.tmp.name) / "kit-file"
        f.write_bytes(b"x")
        with mock.patch.object(kit_verify, "device_token", lambda dev: "fs-uuid-1"):
            fp = kit_verify.fingerprint(f)
        self.assertEqual(fp[0], "fs-uuid-1")
        self.assertEqual(fp[1], os.stat(f).st_ino)

    def test_a_tampered_verdicts_py_is_not_executed_by_the_verifier(self) -> None:
        home = Path(self.tmp.name) / "kit"
        runtime = home / "frostline/runtime/ui-runtime-inputs"
        runtime.mkdir(parents=True)
        canary = Path(self.tmp.name) / "ran"
        (runtime / "verdicts.py").write_text(
            f"open({str(canary)!r}, 'w').write('x')\nraise SystemExit(0)\n"
        )
        module = load(
            "kv_token_kit_verify_home",
            ROOT / "canon/stack/tools/kit_verify.py",
            home=str(home),
        )
        f = Path(self.tmp.name) / "kit-file"
        f.write_bytes(b"x")
        module.fingerprint(f)
        module.device_token(os.stat(f).st_dev)
        self.assertFalse(canary.exists())

    def test_the_verifier_loads_no_kit_file_by_construction(self) -> None:
        source = (ROOT / "canon/stack/tools/kit_verify.py").read_text()
        for needle in (
            "exec_module",
            "import_module",
            "__import__",
            "importlib",
            "exec(",
            "runpy",
        ):
            self.assertNotIn(needle, source)


if __name__ == "__main__":
    unittest.main()
