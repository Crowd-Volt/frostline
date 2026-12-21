"""Every device unit and launch helper runs in one slice of the account's user manager, app-frostline.slice (cgroup
app.slice/app-frostline.slice), so a box can bound all of its devices at once (canon/docs/DEV-BOX.md). The launcher puts them
there and every reader of a unit's cgroup folder looks there first, then directly in app.slice (a unit an older kit launched).
These tests hold each copy of the name to the Go one (canon/go/internal/devicecg Slice) and check the readers' order."""

from __future__ import annotations

import importlib.util
import re
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType
from unittest import mock

ROOT = Path(__file__).resolve().parents[4]
TOOLS = ROOT / "canon/stack/tools"
SLICE = "app-frostline.slice"


def load(name: str, path: Path) -> ModuleType:
    sys.path.insert(0, str(path.parent))
    try:
        spec = importlib.util.spec_from_file_location(name, path)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(path.parent))
    return module


class OneName(unittest.TestCase):
    def test_the_go_name_is_the_slice(self) -> None:
        go = (ROOT / "canon/go/internal/devicecg/devicecg.go").read_text()
        match = re.search(r'const Slice = "([^"]+)"', go)
        assert match is not None
        self.assertEqual(match[1], SLICE)

    def test_the_launcher_and_its_helpers_start_units_in_the_slice(self) -> None:
        launch = (ROOT / "canon/stack/runner/launch.py").read_text()
        self.assertIn(f"DEVICE_SLICE = '{SLICE}'", launch)
        self.assertIn("'--slice=' + DEVICE_SLICE", launch)
        unit = load("frostline_unit_slice", TOOLS / "frostline_unit.py")
        argv = unit.in_helper_scope("ios-linux-app-x", "run", ["/bin/true"])
        self.assertIn(f"--slice={SLICE}", argv[: argv.index("--")])

    def test_every_reader_names_the_slice(self) -> None:
        for relative in (
            "canon/stack/tools/frostline_config.py",
            "canon/stack/tools/frostline_core.py",
            "canon/stack/tools/frostline_forward.py",
            "canon/stack/tools/frostline_forward_lease.py",
            "canon/stack/tools/frostline_fwlease.py",
            "canon/stack/tools/frostline_runs.py",
            "canon/stack/tools/resident-worker/supervise.go",
            "canon/stack/kit/install.sh",
        ):
            with self.subTest(relative):
                self.assertIn(SLICE, (ROOT / relative).read_text())


class LimitUnderTheSlice(unittest.TestCase):
    def test_a_bound_on_the_slice_is_the_launch_units_bound(self) -> None:
        config = load("frostline_config_slice", TOOLS / "frostline_config.py")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            uid = 4242
            app = root / f"user.slice/user-{uid}.slice/user@{uid}.service/app.slice"
            app.mkdir(parents=True)
            with (
                mock.patch.object(config, "CGROUP_ROOT", root),
                mock.patch("os.geteuid", return_value=uid),
            ):
                self.assertEqual(config._unit_cgroup_dir(), app)
                (app / SLICE).mkdir()
                self.assertEqual(config._unit_cgroup_dir(), app / SLICE)


if __name__ == "__main__":
    unittest.main()
