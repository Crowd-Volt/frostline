"""B10 (canon 4.37.18): a prebuilt entry recorded for #1334's extension observer sources matches on an installed box.

The kit records observer-addition-compile on the lab route, where the source is <tree>/canon/extensions/rn/observer/js_console.m;
an installed box compiles /opt/frostline/libexec/frostline/rn/observer/js_console.m. The prebuilt key named that path literally
(only <RUN> and <SRC> were placeholders), so the installed launch found no entry and failed before the first UI
("observer-addition-compile: no prebuilt entry ... for the variants: none"). <EXT> names both, and the source's content is hashed
into the key like a <SRC> file's.
"""

import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[4]
spec = importlib.util.spec_from_file_location(
    "provider_runner_ext", ROOT / "runtime/demoapp-launch/run.py"
)
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


class ExtensionRoot(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.t = Path(tmp.name)

    def test_recorded_and_installed_paths_share_one_key_argument(self) -> None:
        tree = self.t / "tree"
        (tree / "runtime").mkdir(parents=True)
        recorded = tree / "canon/extensions/rn/observer/js_console.m"
        run = self.t / "run-a"
        env = {k: v for k, v in os.environ.items() if k != "FROSTLINE_HOME"}
        with mock.patch.dict(os.environ, env, clear=True):
            lab = runner.prebuilt_norm_arg(
                str(recorded), runner.prebuilt_roots(run, tree / "runtime")
            )
        home = self.t / "opt/frostline"
        installed = home / "libexec/frostline/rn/observer/js_console.m"
        with mock.patch.dict(os.environ, {"FROSTLINE_HOME": str(home)}):
            roots = runner.prebuilt_roots(self.t / "run-b", home / "frostline/runtime")
            box = runner.prebuilt_norm_arg(str(installed), roots)
            self.assertEqual(runner.prebuilt_unnorm_arg(box, roots), str(installed))
        self.assertEqual(lab, "<EXT>/rn/observer/js_console.m")
        self.assertEqual(lab, box)

    def test_run_and_source_placeholders_are_unchanged(self) -> None:
        run, src = self.t / "r/x", self.t / "p/runtime"
        with mock.patch.dict(os.environ, {"FROSTLINE_HOME": str(self.t / "home")}):
            roots = runner.prebuilt_roots(run, src)
            self.assertEqual(runner.prebuilt_norm_arg(f"{run}/a.o", roots), "<RUN>/a.o")
            self.assertEqual(runner.prebuilt_norm_arg(f"{src}/b.m", roots), "<SRC>/b.m")
            self.assertEqual(runner.prebuilt_norm_arg("-O2", roots), "-O2")

    def test_the_addition_sources_come_from_that_root(self) -> None:
        home = self.t / "opt/frostline"
        source = home / "libexec/frostline/rn/observer/js_console.m"
        source.parent.mkdir(parents=True)
        source.write_text("// fixture\n")
        os.chmod(source, 0o644)
        with mock.patch.dict(os.environ, {"FROSTLINE_HOME": str(home)}):
            base, installed = runner.observer_addition_base(home / "frostline/runtime")
            self.assertTrue(installed)
            self.assertEqual(base, home / "libexec/frostline")


if __name__ == "__main__":
    unittest.main()
