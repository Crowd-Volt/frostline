"""canon/stack/core.json is the seal recipe: it pins repository files by path, and `seal.py verify` reports a pinned
path that is gone as missing. A change that deletes a pinned file drops its pin in the same change. The kit build reseals
(`seal.py seal`) before it verifies, so a pinned digest may lag the tree; a pinned path may not. Files a lab makes before it
seals (LAB_MADE) are pinned by every reseal but never committed, so they are not looked for here."""

from __future__ import annotations

import fnmatch
import json
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
STACK = REPO / "canon/stack"

# recipe key -> the folder seal.py resolves its paths against (seal.py verify: STACK / ..., PROVIDER / 'runtime')
FAMILIES = {
    "runner_files": STACK / "runner",
    "tools_files": STACK / "tools",
    "harness_files": STACK / "harness",
    "setup_files": STACK / "setup",
    "sources": REPO / "runtime",
}

# made on the lab before `seal.py seal`, never in git: the runner entry points (runner/gen_runner.py, gen_xct49.py), the XCT
# helper dylib (valtools/c428/build_xct_helper.sh), the setup downloads (tools/frostline_setup.py), and gitignored run logs
LAB_MADE = (
    "canon/stack/runner/run.py",
    "canon/stack/runner/run.py.gen.json",
    "canon/stack/runner/xct-run.py",
    "canon/stack/runner/xct-run.py.gen.json",
    "canon/stack/xct/*.dylib",
    "canon/stack/setup/vendor/*",
    "canon/stack/setup/layouts/*",
    "canon/stack/setup/manifests/*",
    "runtime/*/observed/*.log",
)
# untracked leftovers in the build lab's tree that every release reseal so far has pinned (4.37.7.1, 4.37.8, 4.37.16); seal.py
# pins every file in the folder, so they stay pinned until someone removes them there
LAB_LEFTOVERS = (
    "canon/stack/tools/frostline.py.orig",
    "canon/stack/tools/tests/test_bg_recheck.py",
    "canon/stack/tools/tests/test_logs_tail.py",
    "canon/stack/xct/libFrostlineXCTConfig2.dylib.pre-c427r2",
)


def missing_pins(recipe: dict) -> list[str]:
    pinned = [
        (root, rel) for key, root in FAMILIES.items() for rel in recipe.get(key) or {}
    ]
    pinned += [
        (STACK / "xct", rel)
        for rel in (recipe.get("xct_helper") or {}).get("files") or {}
    ]
    return sorted(
        str((root / rel).relative_to(REPO))
        for root, rel in pinned
        if not (root / rel).is_file()
        and not any(
            fnmatch.fnmatch(str((root / rel).relative_to(REPO)), pattern)
            for pattern in LAB_MADE + LAB_LEFTOVERS
        )
    )


class SealPins(unittest.TestCase):
    def test_every_pinned_path_is_in_the_tree(self) -> None:
        recipe = json.loads((STACK / "core.json").read_text())
        self.assertEqual(
            missing_pins(recipe),
            [],
            "core.json pins files that are gone: drop each pin in the change that deletes its file",
        )

    def test_a_deleted_file_left_pinned_is_reported(self) -> None:
        recipe = {"tools_files": {"seal.py.gone": "0" * 64}, "sources": {}}
        self.assertEqual(missing_pins(recipe), ["canon/stack/tools/seal.py.gone"])

    def test_a_deleted_tracked_file_under_observed_is_reported(self) -> None:
        recipe = {"sources": {"arm-display/observed/x/result.json": "0"}}
        self.assertEqual(
            missing_pins(recipe), ["runtime/arm-display/observed/x/result.json"]
        )

    def test_a_reseal_on_a_lab_passes(self) -> None:
        # what seal.py pins from a lab tree that the repository never holds
        recipe = {
            "runner_files": {"run.py": "0", "xct-run.py.gen.json": "0"},
            "setup_files": {"vendor/7zip/7zzs": "0", "layouts/a.apfs-layout.xz": "0"},
            "tools_files": {"frostline.py.orig": "0"},
            "sources": {
                "arm-display/observed/20261030T145140Z-5e80/server.log": "0",
                "demoapp-launch/observed/x/stderr.log": "0",
            },
            "xct_helper": {"files": {"libFrostlineXCTConfig2.dylib": "0"}},
        }
        self.assertEqual(missing_pins(recipe), [])


if __name__ == "__main__":
    unittest.main()
