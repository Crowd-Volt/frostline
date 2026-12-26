"""A view's plan reads its trees by their names, and says of every entry what it said before. Synthetic files only.
Run with PYTHONDONTWRITEBYTECODE=1 python3 -m unittest test_view_plan (from runtime/ui-runtime-inputs).

The plan of 728,000 names took 14 s, and of 820,000 names twice, in the layer and in the base, 79 s: nearly all of it in path objects
(MEASURED 12-23); it is part of a phone's first start after every update.
"""

import os
import stat
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import base_layer_cache
import resource_view


class Plan(unittest.TestCase):
    def test_every_entry_of_the_base_is_read_as_before(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "Root"
            for d in ("a/b/c", "a b/ü", "shut/in", ".hidden"):
                (base / d).mkdir(parents=True)
            for f in ("a/f", "a/b/c/g", ".hidden/h", "a b/ü/i"):
                (base / f).write_text(f)
            (base / "to-dir").symlink_to(
                "a"
            )  # a link to a folder is an entry, not a way in
            (base / "gone").symlink_to("nowhere")
            (base / "shut").chmod(
                0
            )  # what os.walk may not open it names and leaves out
            seen: dict[str, int] = {}
            opened: set[str] = set()
            for parent, dirs, files in os.walk(base):
                opened.add(os.path.relpath(parent, base))
                for name in dirs + files:
                    p = os.path.join(parent, name)
                    seen[os.path.relpath(p, base)] = os.lstat(p).st_mode
            folders = {r for r, m in seen.items() if stat.S_ISDIR(m)}
            # a layer with one new file in each folder and one below each file: which merge and which are hidden tells every mode
            hidden = {r + "/new" for r in set(seen) - folders} | {"to-dir/f"}
            entries = {r + "/new": ("f", None) for r in seen} | {
                r: ("d" if r in folders else "f", None) for r in seen
            }
            entries["to-dir/f"] = ("f", None)
            kept: dict[str, Any] = {}

            def keep(p: dict[str, Any], dirs: set[str]) -> dict[str, Any]:
                kept.update(dirs=dirs)
                return p

            with (
                mock.patch.object(base_layer_cache, "compact_plan", keep),
                mock.patch.object(base_layer_cache, "_store"),
            ):
                plan = base_layer_cache.cached_plan(
                    resource_view._layer_plan, resource_view.__file__, tmp, "k", {}
                )(base, {"entries": entries, "root": str(base)})
            (base / "shut").chmod(0o700)
        self.assertEqual(plan["merge"], folders)
        self.assertEqual(set(plan["shadowed"]), hidden)
        self.assertEqual(kept["dirs"], opened - {"."} | {""})


if __name__ == "__main__":
    unittest.main()
