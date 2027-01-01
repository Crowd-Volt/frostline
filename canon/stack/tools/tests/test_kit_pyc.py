"""The kit's compiled modules (canon/stack/kit/kit_pyc.py): Python takes them, a changed source is never run from an old one, their bytes do not
depend on who makes them, and nothing else passes for one."""

import importlib.util
import os
import py_compile
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

STACK = Path(__file__).resolve().parents[2]
REPO = STACK.parents[1]
SCRIPT = STACK / "kit/kit_pyc.py"
SPEC = importlib.util.spec_from_file_location("kit_pyc_t", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
P = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(P)

RUNNER = "frostline/runtime/app-runner/run.py"
LOAD = """
import importlib.util, sys
spec = importlib.util.spec_from_file_location('m', sys.argv[1])
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
print(m.answer(), m.answer.__code__.co_filename)
"""


class KitPyc(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(prefix="fl-pyc-")
        self.addCleanup(folder.cleanup)
        self.kit = Path(folder.name).resolve()
        self.source = self.put(RUNNER, "def answer():\n    return 'one'\n")
        self.pyc = self.kit / P.compiled(RUNNER)

    def put(self, rel: str, text: str) -> Path:
        path = self.kit / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def load(self) -> tuple[str, bool]:
        """what the runner's own way to a module answers, and whether Python took the compiled file"""
        p = subprocess.run(
            [sys.executable, "-B", "-I", "-v", "-c", LOAD, str(self.source)],
            capture_output=True,
            text=True,
            check=True,
        )
        return p.stdout, f"code object from '{self.pyc}'" in p.stderr

    def test_a_module_is_loaded_from_it_under_its_own_name(self) -> None:
        self.assertEqual(self.load(), (f"one {self.source}\n", False))
        self.assertEqual(P.write(self.kit), [P.compiled(RUNNER)])
        self.assertEqual(self.load(), (f"one {self.source}\n", True))

    def test_a_changed_source_is_what_runs(self) -> None:
        P.write(self.kit)
        old = self.source.stat()
        self.source.write_text("def answer():\n    return 'two'\n")
        os.utime(
            self.source, ns=(old.st_atime_ns, old.st_mtime_ns)
        )  # nor does the date hide it
        self.assertEqual(self.load(), (f"two {self.source}\n", False))

    def test_the_launcher_starts_from_it(self) -> None:
        for name in ("launch.py", "launch_main.py"):
            self.put("stack/runner/" + name, (STACK / "runner" / name).read_text())
        (self.kit / "stack/tools").symlink_to(STACK / "tools")
        launcher = self.kit / "stack/runner/launch_main.py"
        for compiled in (False, True):
            if compiled:
                self.assertIn(P.compiled("stack/runner/launch.py"), P.write(self.kit))
            p = subprocess.run(
                [sys.executable, "-B", "-v", launcher, "--check-variant", "nokbd"],
                capture_output=True,
                text=True,
                check=True,
            )
            by_path = subprocess.run(
                [sys.executable, "-B", launcher.with_name("launch.py")]
                + ["--check-variant", "nokbd"],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(p.stdout, by_path.stdout)
            pyc = launcher.parent / "__pycache__" / Path(P.compiled("launch.py")).name
            self.assertEqual(f"code object from '{pyc}'" in p.stderr, compiled)

    def test_the_bytes_do_not_depend_on_who_makes_them(self) -> None:
        for name in ("frostline_unit.py", "frostline_pyc.py", "frostline_tree.py"):
            self.put("stack/tools/" + name, (STACK / "tools" / name).read_text())
        P.write(self.kit)
        here = {f.name: f.read_bytes() for f in self.kit.rglob("*.pyc")}
        self.assertEqual(len(here), 4)
        subprocess.run(
            [sys.executable, "-B", "-I", str(SCRIPT), str(self.kit)],
            check=True,
            capture_output=True,
        )
        self.assertEqual(
            here, {f.name: f.read_bytes() for f in self.kit.rglob("*.pyc")}
        )
        for data in here.values():
            self.assertNotIn(str(self.kit).encode(), data)
        self.assertEqual(P.problems(self.kit), [])

    def test_nothing_else_passes_for_one(self) -> None:
        P.write(self.kit)
        good = self.pyc.read_bytes()
        other = self.put("stack/tools/other.py", "x = 1\n")
        P.write(self.kit)
        evil = (self.kit / P.compiled("stack/tools/other.py")).read_bytes()
        cases = {
            "of another source, under this one's hash": good[:16] + evil[16:],
            "a byte more": good + b"\0",
            "never looks at the source": good[:4] + b"\1\0\0\0" + good[8:],
            "no compiled file at all": b"#!/bin/sh\n",
        }
        for what, data in cases.items():
            with self.subTest(what):
                self.pyc.write_bytes(data)
                self.assertEqual(len(P.problems(self.kit)), 1, P.problems(self.kit))
        self.pyc.write_bytes(good)
        self.assertEqual(P.problems(self.kit), [])
        with self.subTest("by its date, not by its hash"):
            py_compile.compile(str(self.source), str(self.pyc), RUNNER)
            self.assertEqual(len(P.problems(self.kit)), 1)
        self.pyc.write_bytes(good)
        with self.subTest("without its source"):
            other.unlink()
            self.assertEqual(len(P.problems(self.kit)), 1)
        (self.kit / P.compiled("stack/tools/other.py")).unlink()
        with self.subTest(
            "beside its source, where Python does not look for it by itself"
        ):
            (self.source.parent / "run.pyc").write_bytes(good)
            self.assertEqual(len(P.problems(self.kit)), 1)
        (self.source.parent / "run.pyc").unlink()
        self.put("docs/x.py", "x = 1\n")
        with self.subTest("of a module that no device imports"):
            self.put("docs/__pycache__/keep", "")
            data = P.made(self.kit / "docs/x.py", "docs/x.py")
            (self.kit / P.compiled("docs/x.py")).write_bytes(data)
            self.assertEqual(len(P.problems(self.kit)), 1)

    def test_every_module_that_the_runner_loads_is_compiled(self) -> None:
        text = (REPO / "runtime/app-runner/run.py").read_text()
        roots = {
            "SRC": "frostline/runtime/",
            "source_root": "frostline/runtime/",
            "INFRA": "infra/runtime-verdict10/",
            "LAB": "infra/ios-linux-lab/",
        }
        loads = re.findall(
            r"\bload\('[\w]+', (SRC|source_root|INFRA|LAB) / '([^']+)'\)", text
        )
        self.assertGreater(len(loads), 15)
        for root, rel in loads:
            self.assertTrue(P.wanted(roots[root] + rel), rel)
        self.assertTrue(P.wanted("frostline/runtime/ui-runtime-inputs/store_trust.py"))
        self.assertTrue(P.wanted("stack/runtimes/runtime_descriptor.py"))
        self.assertFalse(
            P.wanted("frostline/runtime/ui-runtime-inputs/test_view_cache.py")
        )

    def test_the_kit_lists_them_and_holds_no_others(self) -> None:
        """in the builder: after its last clearing of byte code, before the list of the kit's files; and looked at when nothing changes any more"""
        text = (STACK / "kit/make_kit412.py").read_text()
        call = "'-B', '-I', str(S / 'kit/kit_pyc.py'), "
        write, look = (
            text.index(call + "str(STAGE)]"),
            text.index(call + "'--check', str(STAGE)]"),
        )
        self.assertLess(text.rindex("rglob('__pycache__')"), write)
        self.assertLess(
            write, text.index("files = {}\nfor p in sorted(STAGE.rglob('*')):")
        )
        self.assertLess(text.index("_made, content = import_only(STAGE"), look)


if __name__ == "__main__":
    unittest.main()
