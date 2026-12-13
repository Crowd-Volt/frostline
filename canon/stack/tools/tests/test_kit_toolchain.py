"""kit/toolchain.py: the build host's compiler lane copied where a device namespace sees it, with each RUNPATH that named the old
root rewritten to the same folders by $ORIGIN (cctools' ld names its libraries by absolute path under the build account's home)."""

import importlib.util
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import ModuleType

TOOLCHAIN = Path(__file__).resolve().parents[2] / "kit/toolchain.py"


def module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("kit_toolchain", TOOLCHAIN)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class RunpathTest(unittest.TestCase):
    def test_a_copied_tool_finds_its_libraries_beside_it_not_under_the_old_root(
        self,
    ) -> None:
        cc = shutil.which("cc")
        if not cc:
            self.skipTest("no C compiler here")
        top = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, top, True)
        old = top / "home/someone/work/ios-linux-lab/native-build"
        (old / "tools/cctools/bin").mkdir(parents=True)
        (old / "tools/cctools/lib").mkdir(parents=True)
        (top / "lib.c").write_text("int answer(void) { return 42; }\n")
        (top / "main.c").write_text(
            "int answer(void);\nint main(void) { return answer() == 42 ? 0 : 1; }\n"
        )
        lib, tool = old / "tools/cctools/lib/libanswer.so", old / "tools/cctools/bin/ld"
        subprocess.run(
            [cc, "-shared", "-fPIC", "-o", str(lib), str(top / "lib.c")], check=True
        )
        subprocess.run(
            [
                cc,
                "-o",
                str(tool),
                str(top / "main.c"),
                "-L",
                str(lib.parent),
                "-lanswer",
                f"-Wl,-rpath,{old}/tools/cctools/lib:/usr/lib/kept",
                "-Wl,--enable-new-dtags",
            ],
            check=True,
        )
        new = top / "opt/frostline-toolchain"
        shutil.copytree(old, new, symlinks=True)
        shutil.rmtree(old)  # the old root is gone, as a device namespace hides it
        self.assertEqual(
            module().runpath_fix(str(new / "tools/cctools/bin/ld"), str(old), str(new)),
            "$ORIGIN/../lib:/usr/lib/kept",
        )
        self.assertEqual(
            subprocess.run(
                [str(new / "tools/cctools/bin/ld")], env={}, check=False
            ).returncode,
            0,
        )
        self.assertIsNone(
            module().runpath_fix(str(new / "tools/cctools/bin/ld"), str(old), str(new)),
            "nothing left to change",
        )

    def test_a_file_that_is_not_an_elf_is_left_alone(self) -> None:
        with tempfile.NamedTemporaryFile("wb", delete=False) as f:
            f.write(b"#!/bin/sh\n")
        self.addCleanup(os.unlink, f.name)
        self.assertIsNone(module().runpath_fix(f.name, "/old", "/new"))


if __name__ == "__main__":
    unittest.main()
