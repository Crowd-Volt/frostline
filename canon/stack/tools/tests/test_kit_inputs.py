"""The kit build reads one inputs file (stack/kit/kit_inputs.py) and nothing of a lab's.

The file names every folder the build reads besides the tree it runs from; a refusal names the key. build.sh, make_kit412.py
and seal.py take it with --inputs. make_kit412.py takes the derived trees only from the inputs' `derived` folder, after
checks against the derive.json records derive_inputs.py wrote. Everything here runs in the exported tree; the checks of the
tree's private callers are in test_kit_inputs_private.py."""

from __future__ import annotations

import ast
import contextlib
import hashlib
import importlib.util
import io
import json
import lzma
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest import mock

STACK = Path(__file__).resolve().parents[2]
KIT = STACK / "kit"
REPO = STACK.parents[1]


def load(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


KI = load("kit_inputs_under_test", KIT / "kit_inputs.py")


def builder(*names: str) -> dict[str, Any]:
    # The builder stages a kit at import time, so only these functions are loaded.
    tree = ast.parse((KIT / "make_kit412.py").read_text())
    tree.body = [
        n
        for n in tree.body
        if isinstance(n, ast.FunctionDef) and n.name in names + ("sha",)
    ]
    scope = {"json": json, "Path": Path, "hashlib": hashlib, "importlib": importlib}
    exec(compile(tree, "make_kit412.py", "exec"), scope)
    return scope


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class Inputs(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.good = {"format": KI.FORMAT, "xct": "build"}
        for key in KI.PATHS:
            (self.root / key).mkdir()
            self.good[key] = str(self.root / key)

    def refused(self, data: object, key: str) -> str:
        with self.assertRaises(KI.InputsError) as caught:
            KI.check(data)
        self.assertIn(repr(key), str(caught.exception))
        return str(caught.exception)

    def test_a_complete_file_is_taken_as_it_is(self) -> None:
        self.assertEqual(KI.check(self.good), self.good)
        without = {k: v for k, v in self.good.items() if k not in KI.OPTIONAL}
        self.assertEqual(KI.check(dict(without, xct="omit")), dict(without, xct="omit"))

    def test_each_required_key_is_required_and_named(self) -> None:
        for key in KI.REQUIRED:
            self.refused({k: v for k, v in self.good.items() if k != key}, key)

    def test_an_unknown_key_is_refused_by_name(self) -> None:
        self.refused(dict(self.good, canon=str(self.root)), "canon")

    def test_another_format_is_refused(self) -> None:
        self.refused(dict(self.good, format="frostline-kit-inputs-0"), "format")

    def test_the_harness_goes_with_infra_and_only_with_it(self) -> None:
        self.refused({k: v for k, v in self.good.items() if k != "harness"}, "harness")
        self.assertIn(
            "needs key 'infra'",
            self.refused(
                {k: v for k, v in self.good.items() if k != "infra"}, "harness"
            ),
        )
        tree = {k: v for k, v in self.good.items() if k not in ("infra", "harness")}
        self.assertEqual(KI.check(tree), tree)

    def test_the_xct_additions_go_with_the_xct_helper(self) -> None:
        self.assertIn(
            "needs 'xct': 'build'",
            self.refused(dict(self.good, xct="omit"), "additions_xct"),
        )

    def test_xct_is_build_or_omit_and_build_needs_the_sdk(self) -> None:
        self.refused(dict(self.good, xct="yes"), "xct")
        self.refused({k: v for k, v in self.good.items() if k != "sdk"}, "sdk")

    def test_every_path_is_absolute_and_an_existing_folder(self) -> None:
        for key in KI.PATHS:
            self.assertIn("absolute", self.refused(dict(self.good, **{key: key}), key))
            self.assertIn(
                "names no folder",
                self.refused(dict(self.good, **{key: str(self.root / "missing")}), key),
            )
            self.refused(dict(self.good, **{key: 7}), key)

    def test_not_an_object_is_refused(self) -> None:
        with self.assertRaises(KI.InputsError):
            KI.check([self.good])

    def test_write_then_get_round_trips_and_check_refuses_with_exit_2(self) -> None:
        path = self.root / "inputs.json"
        pairs = [f"{k}={v}" for k, v in self.good.items() if k != "format"]
        self.assertEqual(KI.main(["write", str(path), *pairs]), 0)
        self.assertEqual(json.loads(path.read_text()), self.good)
        self.assertEqual(KI.main(["check", str(path)]), 0)
        got = subprocess.run(
            ["python3", "-B", str(KIT / "kit_inputs.py"), "get", str(path), "core"],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(got.stdout.strip(), self.good["core"])
        path.write_text(json.dumps({k: v for k, v in self.good.items() if k != "work"}))
        bad = subprocess.run(
            ["python3", "-B", str(KIT / "kit_inputs.py"), "check", str(path)],
            capture_output=True,
            text=True,
        )
        self.assertEqual(bad.returncode, 2)
        self.assertIn("kit inputs refused", bad.stderr)
        self.assertIn("'work'", bad.stderr)

    def test_write_refuses_a_key_given_twice_and_a_bad_pair(self) -> None:
        path = self.root / "inputs.json"
        with self.assertRaisesRegex(KI.InputsError, "'core' is given twice"):
            KI.write(path, ["core=/a", "core=/b"])
        with self.assertRaisesRegex(KI.InputsError, "not KEY=VALUE"):
            KI.write(path, ["core"])
        self.assertFalse(path.exists())


class Derived(unittest.TestCase):
    """derived_records, derived_file and derived_tree_files against a derived folder as derive_inputs.py writes it."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.derived = Path(tmp.name)
        self.b = builder("derived_records", "derived_file", "derived_tree_files")
        self.want = {
            "format": "frostline-derived-1",
            "runtime_build": "24B8117",
            "fingerprint": "f" * 64,
            "spec_sha256": "s" * 64,
            "script_sha256": "c" * 64,
            "xct": "build",
        }
        self.font = b"font bytes"
        (self.derived / "font/files").mkdir(parents=True)
        (self.derived / "font/files/a.ttf").write_bytes(self.font)
        layout = {
            "entries": [
                {"p": "a.ttf", "h": sha(self.font), "src": "kit"},
                {"p": "b.ttf", "src": "runtime"},
            ]
        }
        (self.derived / "font/layout.json").write_text(json.dumps(layout))
        self.layout = layout
        self.write_folder(
            "font",
            {
                "files/a.ttf": sha(self.font),
                "layout.json": sha((self.derived / "font/layout.json").read_bytes()),
            },
        )
        (self.derived / "derive.json").write_text(
            json.dumps(dict(self.want, folders=["font"], differs_from_release=[]))
        )

    def write_folder(self, folder: str, files: dict[str, str], **extra: str) -> None:
        (self.derived / folder / "derive.json").write_text(
            json.dumps(
                dict(
                    {"folder": folder, "fingerprint": "f" * 64, "files": files}, **extra
                )
            )
        )

    def test_records_of_a_matching_derive(self) -> None:
        records = self.b["derived_records"](self.derived, self.want)
        self.assertEqual(sorted(records["font"]), ["files/a.ttf", "layout.json"])
        self.assertEqual(
            self.b["derived_file"](self.derived, records, "font", "files/a.ttf"),
            self.derived / "font/files/a.ttf",
        )
        self.assertEqual(
            self.b["derived_tree_files"](self.layout, records, "font"),
            {"a.ttf": sha(self.font)},
        )

    def test_a_derive_for_another_build_is_refused_naming_the_derived_key(self) -> None:
        for key in self.want:
            with self.assertRaisesRegex(
                SystemExit, f"inputs' 'derived' folder .* was made with {key}"
            ):
                self.b["derived_records"](
                    self.derived, dict(self.want, **{key: "other"})
                )

    def test_a_folder_record_of_another_runtime_is_refused(self) -> None:
        self.write_folder("font", {}, fingerprint="0" * 64)
        with self.assertRaisesRegex(
            SystemExit, "font/derive.json of another folder or runtime"
        ):
            self.b["derived_records"](self.derived, self.want)

    def test_a_derive_that_differs_from_the_release_is_refused(self) -> None:
        # derive_inputs.py names each spec file whose derived bytes differ from the release it was made from
        top = json.loads((self.derived / "derive.json").read_text())
        for differs in (["derive/icu/layout.json"], None):
            top["differs_from_release"] = differs
            (self.derived / "derive.json").write_text(json.dumps(top))
            with self.assertRaisesRegex(SystemExit, "differs from the release in"):
                self.b["derived_records"](self.derived, self.want)

    def test_no_derive_json_is_refused(self) -> None:
        (self.derived / "derive.json").unlink()
        with self.assertRaisesRegex(SystemExit, "no readable derive.json"):
            self.b["derived_records"](self.derived, self.want)

    def test_an_edited_or_unrecorded_file_is_refused(self) -> None:
        records = self.b["derived_records"](self.derived, self.want)
        with self.assertRaisesRegex(SystemExit, "has no font/files/c.ttf"):
            self.b["derived_file"](self.derived, records, "font", "files/c.ttf")
        (self.derived / "font/files/a.ttf").write_bytes(b"edited")
        with self.assertRaisesRegex(SystemExit, "differs from its derive.json"):
            self.b["derived_file"](self.derived, records, "font", "files/a.ttf")

    def test_a_layout_that_disagrees_with_files_is_refused(self) -> None:
        records = self.b["derived_records"](self.derived, self.want)
        self.layout["entries"].append({"p": "extra.ttf", "h": "0" * 64, "src": "kit"})
        with self.assertRaisesRegex(SystemExit, "disagree \\(first: extra.ttf\\)"):
            self.b["derived_tree_files"](self.layout, records, "font")


class BuildScript(unittest.TestCase):
    def run_build(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(KIT / "build.sh"), *args],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
        )

    def test_no_inputs_is_refused_before_any_work(self) -> None:
        with tempfile.TemporaryDirectory() as out:
            done = self.run_build("--out", out)
            self.assertEqual(done.returncode, 2)
            self.assertIn("--inputs FILE required", done.stdout)
            self.assertEqual(os.listdir(out), [])

    def test_a_bad_inputs_file_is_refused_by_its_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            inputs = Path(tmp) / "inputs.json"
            inputs.write_text(json.dumps({"format": KI.FORMAT, "xct": "omit"}))
            done = self.run_build("--inputs", str(inputs), "--out", tmp)
            self.assertEqual(done.returncode, 2)
            self.assertIn("missing key 'runtime'", done.stderr)

    def test_a_kit_without_the_record_folder_is_refused_before_any_build(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data = {"format": KI.FORMAT, "xct": "omit"}
            for key in ("runtime", "derived", "core", "cache", "work"):
                (Path(tmp) / key).mkdir()
                data[key] = str(Path(tmp) / key)
            inputs = Path(tmp) / "inputs.json"
            inputs.write_text(json.dumps(data))
            out = Path(tmp) / "out"
            out.mkdir()
            done = self.run_build("--inputs", str(inputs), "--out", str(out))
            self.assertEqual(done.returncode, 2)
            self.assertIn("names no 'record'", done.stdout)
            self.assertEqual(os.listdir(out), [])
            text = (KIT / "build.sh").read_text()
            self.assertLess(
                text.index('get "$INPUTS" record'),
                text.index('bash "$HERE/go-pins.sh"'),
            )

    def tree_build(
        self, tmp: Path, git: bool, *extra: str
    ) -> subprocess.CompletedProcess[str]:
        """build.sh in a fake checkout (canon/stack/kit/), its seal.py a stub that says how it was called, run as a tree
        build (no infra) of a --bootstrap kit on an arm64-looking host"""
        kit = tmp / "src/canon/stack/kit"
        kit.mkdir(parents=True)
        for name in ("build.sh", "kit_inputs.py"):
            (kit / name).write_bytes((KIT / name).read_bytes())
        (kit.parent / "seal.py").write_text(
            "import sys\nprint('stub seal', *sys.argv[1:])\nsys.exit(3)\n"
        )
        (kit.parent / "core.json").write_text("not the tree build's recipe")
        if git:
            env = dict(
                os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1"
            )
            for argv in (
                ["init", "-q"],
                ["add", "-A"],
                [
                    "-c",
                    "user.name=t",
                    "-c",
                    "user.email=t@example.invalid",
                    "commit",
                    "-qm",
                    "t",
                ],
            ):
                subprocess.run(["git", *argv], cwd=tmp / "src", check=True, env=env)
        data = {"format": KI.FORMAT, "xct": "omit"}
        for key in ("runtime", "derived", "core", "cache", "work"):
            (tmp / key).mkdir()
            data[key] = str(tmp / key)
        (tmp / "inputs.json").write_text(json.dumps(data))
        shim = tmp / "shim"
        shim.mkdir()
        (shim / "uname").write_text("#!/bin/sh\necho aarch64\n")
        (shim / "uname").chmod(0o755)
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env["PATH"] = f"{shim}:{env['PATH']}"
        return subprocess.run(
            [
                "bash",
                str(kit / "build.sh"),
                "--inputs",
                str(tmp / "inputs.json"),
                "--out",
                str(tmp / "out"),
                "--bootstrap",
                *extra,
            ],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            env=env,
        )

    def test_a_tree_build_seals_from_its_inputs_and_reads_no_lab_recipe(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            done = self.tree_build(Path(tmp), git=True)
            self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
            # a tree build's core is a public one: without --release its seal is a contributor seal (#2866)
            self.assertIn(
                f"stub seal seal --inputs {tmp}/inputs.json --not-a-release",
                done.stdout,
            )
            self.assertNotIn("verify", done.stdout)

    def test_a_tree_build_with_release_makes_a_release_seal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            done = self.tree_build(Path(tmp), True, "--release", "4.38.40")
            self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
            self.assertIn(
                f"stub seal seal --inputs {tmp}/inputs.json --release 4.38.40\n",
                done.stdout,
            )

    def test_a_tree_build_outside_a_git_checkout_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            done = self.tree_build(Path(tmp), git=False)
            self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
            self.assertIn(f"the checkout {tmp}/src is no git checkout", done.stdout)
            self.assertNotIn("stub seal", done.stdout)

    def test_the_build_has_no_canon_flag_and_hands_its_inputs_to_the_builder(
        self,
    ) -> None:
        text = (KIT / "build.sh").read_text()
        self.assertNotIn("--canon", text)
        self.assertIn('make_kit412.py" "$stage" --inputs "$INPUTS"', text)
        self.assertIn('CANON=$(cd "$HERE/../.." && pwd)', text)


class FromARealDerive(unittest.TestCase):
    """derive_inputs.derive() output, as test_derive_inputs.py makes it from a synthetic runtime, read the way make_kit412.py
    and seal.py read it."""

    def setUp(self) -> None:
        self.top = Path(self.enterContext(tempfile.TemporaryDirectory()))
        TD = load(
            "test_derive_inputs_for_kit",
            Path(__file__).with_name("test_derive_inputs.py"),
        )
        self.f = TD.Fixture(self.top)
        self.DI = TD.DI
        self.out = self.top / "out"
        with (
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.record = self.f.derive(out=self.out)
        self.b = builder("derived_records", "derived_file", "derived_tree_files")
        self.want = {
            "format": self.DI.FORMAT,
            "runtime_build": TD.BUILD,
            "fingerprint": self.f.pin,
            "spec_sha256": sha((self.f.spec / "spec.json").read_bytes()),
            "script_sha256": sha((KIT / "derive_inputs.py").read_bytes()),
            "xct": "omit",
        }

    def test_the_builder_takes_every_derived_file_it_ships(self) -> None:
        records = self.b["derived_records"](self.out, self.want)
        self.assertEqual(sorted(records), sorted(self.record["folders"]))
        for folder in self.DI.TREES.values():
            layout = json.loads((self.out / folder / "layout.json").read_text())
            files = self.b["derived_tree_files"](layout, records, folder)
            self.assertTrue(files, folder)
            for rel, digest in files.items():
                got = self.b["derived_file"](self.out, records, folder, "files/" + rel)
                self.assertEqual(sha(got.read_bytes()), digest, (folder, rel))
        for name in ("receipt.json", "manifest.jsonl"):
            self.assertTrue(
                self.b["derived_file"](
                    self.out, records, self.DI.TRANSFER, name
                ).is_file()
            )
        inventory = self.b["derived_file"](
            self.out, records, "runtime-base", "inventory.jsonl.xz"
        )
        self.assertEqual(sha(lzma.decompress(inventory.read_bytes())), self.f.pin)

    def test_the_seal_takes_each_additions_tree_from_it(self) -> None:
        seal = load("seal_for_kit_inputs", STACK / "seal.py")
        for folder in ("additions", "additions-glass", "additions-car"):
            tree = seal.derived_tree(self.out, folder)
            self.assertEqual(tree, self.out / folder / "tree")
        (self.out / "additions/tree/receipt.json").chmod(0o644)
        (self.out / "additions/tree/receipt.json").write_text("{}")
        with self.assertRaisesRegex(
            SystemExit, "no additions/tree whose receipt.json its derive.json records"
        ):
            seal.derived_tree(self.out, "additions")

    def test_a_derive_from_another_spec_or_script_is_refused(self) -> None:
        for key in ("spec_sha256", "script_sha256", "fingerprint"):
            with self.assertRaisesRegex(SystemExit, "made with " + key):
                self.b["derived_records"](self.out, dict(self.want, **{key: "0" * 64}))


class KitShapes(unittest.TestCase):
    """With a `download` folder the kit has the download route and the catalog refusals apply (a complete runtime needs
    its staged manifest); without one it is the import-only kit, made by kit_variant.py's own transform."""

    def setUp(self) -> None:
        self.stage = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.b = builder("import_only")
        self.text = (KIT / "make_kit412.py").read_text()

    def staged(self) -> dict[str, Any]:
        """a staged kit as make_kit412.py leaves it before its hygiene step: its pins and the download route's files"""
        files = {
            "THIRD-PARTY-NOTICES": (STACK / "legal/THIRD-PARTY-NOTICES").read_bytes(),
            "stack/tools/frostline_fetch.py": b"# the download route\n",
            "stack/setup/manifests/a.manifest.jsonl.xz": b"manifest",
            "stack/setup/tools.json": json.dumps(
                {"tools": {"ipsw": {}, "apple_root_ca": {}, "zstd": {}}}
            ).encode(),
            "stack/runtimes/runtime_descriptor.py": (
                STACK / "runtimes/runtime_descriptor.py"
            ).read_bytes(),
            "derive/font/layout.json": json.dumps(
                {"entries": [{"p": "a", "h": "a" * 64}]}
            ).encode(),
        }
        for rel, data in files.items():
            (self.stage / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.stage / rel).write_bytes(data)
        listed = {rel: sha(data) for rel, data in files.items()}
        content = sha(json.dumps(listed, sort_keys=True).encode())
        pins = {"version": "4.12.0", "content_sha256": content, "files": listed}
        (self.stage / "stack/KIT-FILES.json").write_text(json.dumps(pins))
        (self.stage / "stack/core.json").write_text(
            json.dumps({"kit": {"recipe_content_sha256": content}})
        )
        (self.stage / "stack/KIT-VERSION.json").write_text(
            json.dumps({"content_sha256": content})
        )
        return pins

    def test_no_download_makes_the_import_only_kit(self) -> None:
        before = self.staged()
        inventory = self.stage.parent / (self.stage.name + "-inventory.jsonl.xz")
        self.addCleanup(inventory.unlink)
        inventory.write_bytes(
            lzma.compress(json.dumps({"p": "a", "h": "a" * 64}).encode() + b"\n")
        )
        made, content = self.b["import_only"](
            self.stage, inventory, KIT / "kit_variant.py"
        )
        self.assertFalse((self.stage / "stack/tools/frostline_fetch.py").exists())
        self.assertFalse((self.stage / "stack/setup/manifests").exists())
        self.assertEqual(
            sorted(
                json.loads((self.stage / "stack/setup/tools.json").read_text())["tools"]
            ),
            ["zstd"],
        )
        self.assertEqual(
            (self.stage / "THIRD-PARTY-NOTICES").read_bytes(),
            (STACK / "legal/THIRD-PARTY-NOTICES.import-only").read_bytes(),
        )
        self.assertNotIn("a" * 64, (self.stage / "derive/font/layout.json").read_text())
        self.assertGreaterEqual(made["removed"], 2)
        pins = json.loads((self.stage / "stack/KIT-FILES.json").read_text())
        self.assertEqual(pins["content_sha256"], content)
        self.assertNotEqual(content, before["content_sha256"])
        self.assertIn(content, (self.stage / "stack/KIT-VERSION.json").read_text())

    def test_the_builder_runs_the_transform_only_without_download(self) -> None:
        calls = [
            node
            for node in ast.walk(ast.parse(self.text))
            if isinstance(node, ast.If)
            and ast.unparse(node.test) == "DOWNLOAD is None"
            and "import_only(" in ast.unparse(node)
        ]
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.text.count("import_only(STAGE"), 1)
        self.assertIn("S / 'kit/kit_variant.py')", self.text)

    def test_with_download_the_catalog_refusals_apply(self) -> None:
        # the builder hands the download folder to check_catalog: a complete runtime with neither its staged manifest nor a
        # pinned fingerprint is refused (one that pins its fingerprint is set up by it, #2829)
        self.assertIn("_cat = _rd.check_catalog(DOWNLOAD)", self.text)
        rd = load(
            "runtime_descriptor_for_kit", STACK / "runtimes/runtime_descriptor.py"
        )
        rd.check_catalog(self.stage)
        cat = rd.catalog()
        unpinned = {
            k: dict(d, pins={}) if d["status"] == "complete" else d
            for k, d in cat["docs"].items()
        }
        with (
            mock.patch.object(rd, "catalog", return_value=dict(cat, docs=unpinned)),
            self.assertRaisesRegex(
                rd.DescriptorError,
                "complete runtime with neither its staged manifest .* nor a pinned fingerprint",
            ),
        ):
            rd.check_catalog(self.stage)
        self.assertEqual(rd.check_catalog(None)["unstaged_partial"], [])


class HarnessPin(unittest.TestCase):
    """The kit ships the arm-hello harness from the root of the launch inputs it vendors (the provider tree's runtime/, or a
    lab's harness folder with the lab's infrastructure), and those inputs must pin that harness lock."""

    def test_a_vendored_pin_of_another_lock_is_refused(self) -> None:
        problem = builder("harness_pin_problem")["harness_pin_problem"]
        with tempfile.TemporaryDirectory() as tmp:
            lock, inputs = Path(tmp) / "hello.lock.json", Path(tmp) / "inputs.json"
            lock.write_text("{}")
            inputs.write_text(json.dumps({"baseline_hello_lock_sha256": sha(b"{}")}))
            self.assertIsNone(problem(inputs, lock))
            inputs.write_text(json.dumps({"baseline_hello_lock_sha256": "b" * 64}))
            self.assertIn("pins the harness lock bbbbbbbbbbbb", problem(inputs, lock))

    def test_the_tree_pins_its_own_harness(self) -> None:
        problem = builder("harness_pin_problem")["harness_pin_problem"]
        runtime = REPO / "runtime"
        for folder in ("arm-workqueue", "arm-cpu-query"):
            self.assertIsNone(
                problem(
                    runtime / folder / "inputs.json",
                    runtime / "arm-hello/hello.lock.json",
                ),
                folder,
            )

    def test_the_harness_comes_from_the_root_of_its_pin(self) -> None:
        text = (KIT / "make_kit412.py").read_text()
        self.assertIn(
            "HELLO = PROVIDER / 'runtime' if FROM_TREE else Path(INPUTS['harness'])",
            text,
        )
        self.assertLess(
            text.index("FROM_TREE = not _lab_only"), text.index("HELLO = PROVIDER / ")
        )
        self.assertFalse((KIT / "frozen-hello").exists())


class NoLabFolder(unittest.TestCase):
    """No lab or home folder of a machine is named by the kit build: not in any string of its Python (module values,
    function bodies, f-strings), not on any line of its shell scripts. The scrub patterns that rewrite such paths in
    recorded steps name them by pattern only."""

    PYTHON = (
        "make_kit412.py",
        "kit_inputs.py",
        "derive_inputs.py",
        "fetch_rnskia.py",
        "fetch_canvaskit.py",
        "kit_variant.py",
    )
    SHELL = ("build.sh", "go-pins.sh")
    PATH = re.compile(
        r"/home/[A-Za-z_][\w.-]*|/run/(?:user/\d|ios-linux-lab-\d)|/Users/[A-Za-z_]"
    )

    def strings(self, path: Path) -> list[tuple[int, str]]:
        out = []
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                out.append((node.lineno, node.value))
        return out

    def test_no_python_string_names_a_machine_folder(self) -> None:
        for path in [KIT / n for n in self.PYTHON] + [STACK / "seal.py"]:
            for line, text in self.strings(path):
                self.assertIsNone(
                    self.PATH.search(text), f"{path.name}:{line}: {text[:80]}"
                )
                self.assertNotEqual(text, "HOME", f"{path.name}:{line} reads $HOME")

    def test_no_python_reads_the_home_folder(self) -> None:
        for path in [KIT / n for n in self.PYTHON] + [STACK / "seal.py"]:
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.Attribute) and node.attr in (
                    "home",
                    "expanduser",
                ):
                    self.fail(f"{path.name}:{node.lineno} reads the home folder")

    def test_no_shell_line_names_a_machine_folder(self) -> None:
        for name in self.SHELL:
            for n, line in enumerate((KIT / name).read_text().splitlines(), 1):
                if line.lstrip().startswith("#"):
                    continue
                self.assertNotRegex(
                    line, r"/home/|/run/|\$HOME|\$\{HOME|~/", f"{name}:{n}"
                )

    def test_the_scan_finds_what_it_looks_for(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            probe = Path(tmp) / "probe.py"
            probe.write_text("def f():\n    return f'/run/ios-linux-lab-1000/{1}'\n")
            self.assertTrue(any(self.PATH.search(s) for _, s in self.strings(probe)))


if __name__ == "__main__":
    unittest.main()
