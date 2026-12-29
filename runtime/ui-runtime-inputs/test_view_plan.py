"""A view's plan reads its trees by their names, and says of every entry what it said before. Synthetic files only.
Run with PYTHONDONTWRITEBYTECODE=1 python3 -m unittest test_view_plan (from runtime/ui-runtime-inputs).

The plan of 728,000 names took 14 s, and of 820,000 names twice, in the layer and in the base, 79 s: nearly all of it in path objects
(MEASURED 12-23); it is part of a phone's first start after every update.
"""

import contextlib
import os
import re
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import base_layer_cache
import resource_view


class Plan(unittest.TestCase):
    def test_every_entry_of_the_base_is_read_as_before(self) -> None:
        self.reads_as_before()

    def test_many_hands_read_the_same(self) -> None:
        with mock.patch.object(base_layer_cache, "WALK_ALONE_S", 0):
            self.reads_as_before()

    def test_a_slow_disk_is_read_by_many_hands_and_a_quick_one_by_one(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for i in range(40):
                (Path(tmp) / f"{i:02d}/in").mkdir(parents=True)
                (Path(tmp) / f"{i:02d}/f").write_text("x")
            alone = base_layer_cache.walk_modes(tmp)
            self.assertEqual((len(alone[1]), len(alone[2])), (121, 81))
            real, hands = os.scandir, set()
            four = threading.Barrier(4)

            def slow(path: str) -> Any:
                if threading.current_thread() is not threading.main_thread():
                    hands.add(threading.get_ident())
                    if len(hands) <= 4 and path.endswith("/in"):
                        with contextlib.suppress(threading.BrokenBarrierError):
                            four.wait(5)  # four folders are open at one time
                            met.append(path)
                return real(path)

            met: list[str] = []
            with mock.patch.object(base_layer_cache.os, "scandir", slow):
                self.assertEqual(base_layer_cache.walk_modes(tmp), alone)
                self.assertEqual(hands, set())
                with (
                    mock.patch.object(base_layer_cache, "WALK_ALONE_S", 0),
                    mock.patch.object(base_layer_cache, "WALK_HANDS", 4),
                ):
                    self.assertEqual(base_layer_cache.walk_modes(tmp), alone)
        self.assertEqual(len(hands), 4)
        self.assertGreaterEqual(len(met), 4)

    def test_an_entry_that_goes_away_under_the_walk_ends_it(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "a").mkdir()
            (Path(tmp) / "a/f").write_text("x")

            class Gone:
                path = tmp + "/a/f"

                def stat(self, *, follow_symlinks: bool) -> os.stat_result:
                    raise FileNotFoundError(2, "gone", self.path)

            class Listing(list[Any]):
                def __enter__(self) -> "Listing":
                    return self

                def __exit__(self, *_: object) -> None:
                    pass

            real = os.scandir

            def going(path: str) -> Any:
                return Listing([Gone()]) if path.endswith("/a") else real(path)

            for alone in (60, 0):
                with (
                    mock.patch.object(base_layer_cache, "WALK_ALONE_S", alone),
                    mock.patch.object(base_layer_cache.os, "scandir", going),
                    self.assertRaises(FileNotFoundError),
                ):
                    base_layer_cache.walk_modes(tmp)

    def test_a_first_start_reads_the_names_once(self) -> None:
        """the key and the plan are made of one reading: 820,000 names were read twice, each time from the disk where it is cold"""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "Root"
            (base / "a/b").mkdir(parents=True)
            (base / "a/f").write_text("x")
            real, read = os.scandir, []

            def counted(path: str) -> Any:
                read.append(str(path))
                return real(path)

            layer = {"entries": {"a/new": ("f", None)}, "root": str(base)}
            with mock.patch.object(base_layer_cache, "_store"):
                with mock.patch.object(os, "scandir", counted):
                    plan = base_layer_cache.cached_plan(
                        resource_view._layer_plan, resource_view.__file__, tmp, "k", {}
                    )(base, layer)
            self.assertEqual(sorted(read), sorted(str(base / x) for x in ("", "a", "a/b")))
            self.assertEqual(plan["merge"], resource_view._layer_plan(base, layer)["merge"])

    def reads_as_before(self) -> None:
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


class KeptPlan(unittest.TestCase):
    """A plan is kept under a name made of all that it depends on. One change at a time, the entry's time put back where it can be: a plan
    that was made before the change is not taken after it."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = Path(tmp.name)
        self.base = self.top / "Root"
        (self.base / "a").mkdir(parents=True)
        for name in ("f", "g"):
            (self.base / "a" / name).write_text("twelve bytes")
        self.source = self.top / "view.py"
        self.source.write_text("v1")
        self.kept = self.top / "kept"
        self.kept.mkdir()

    def state(self, key: str = "layer", off: tuple[str, ...] = ()) -> str:
        """how a start gets its plan now: 'miss' = made anew"""

        def real(base: Path, *_a: object, **_k: object) -> dict[str, Any]:
            nothing: dict[str, Any] = {"entries": {}, "children": {}}
            return dict(nothing, root=base, merge=set(), expand=set())

        info: dict[str, Any] = {}
        base_layer_cache.cached_plan(real, self.source, self.kept, key, info, off)(
            self.base, {}
        )
        return info["plan_cache"]

    def test_a_change_of_the_base_makes_a_new_plan(self) -> None:
        a = self.base / "a"

        def other_file(name: str) -> None:  # the same but for its inode
            was = (a / "f").stat()
            new = self.top / name
            new.write_text("twelve bytes")
            new.chmod(was.st_mode)
            os.utime(new, ns=(was.st_atime_ns, was.st_mtime_ns))
            new.replace(a / "f")

        def longer() -> None:
            was = (a / "g").stat()
            (a / "g").write_text("longer than twelve bytes")
            os.utime(a / "g", ns=(was.st_atime_ns, was.st_mtime_ns))

        for change in (
            lambda: (a / "f").chmod(0o700),
            lambda: os.utime(a / "f", ns=(1, 1)),
            lambda: other_file("n"),
            longer,
            lambda: (a / "f").rename(a / "f2"),
            lambda: (a / "new").symlink_to("g"),
            lambda: (a / "g").unlink(),
        ):
            folder = a.stat()
            self.assertIn(self.state(), ("miss", "compact-hit"))
            self.assertEqual(self.state(), "compact-hit")
            change()
            os.utime(a, ns=(folder.st_atime_ns, folder.st_mtime_ns))
            self.assertEqual(self.state(), "miss")

    def test_so_does_a_change_of_what_is_laid_over_it_or_of_the_builder(self) -> None:
        self.assertEqual([self.state(), self.state()], ["miss", "compact-hit"])
        self.assertEqual(self.state("another layer"), "miss")
        self.source.write_text("v2")
        self.assertEqual([self.state(), self.state()], ["miss", "compact-hit"])

    def test_a_kill_switch_of_the_view_never_leaves_its_plan_to_a_start_without_it(
        self,
    ) -> None:
        self.assertEqual(resource_view.switched_off(), [])
        self.assertEqual(self.state(), "miss")
        text = Path(resource_view.__file__).read_text()
        switches = set(
            re.findall(r"environ\.get\(\s*'(FROSTLINE_VIEW_\w+)'", text)
            + re.findall(r"said\('(FROSTLINE_VIEW_\w+)'\)", text)
        )
        self.assertEqual(len(switches), 8)
        seen = {()}
        for name in switches:
            thrown = {name: "1" if name.endswith("COPY_ALL") else "0"}
            ran = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-c",
                    "import resource_view; print(*resource_view.switched_off())",
                ],
                cwd=Path(resource_view.__file__).parent,
                env=os.environ | thrown,
                capture_output=True,
                text=True,
                check=True,
            )
            off = tuple(ran.stdout.split())
            self.assertEqual(len(off), 1, name)  # a new switch has to be named there
            seen.add(off)
            self.assertEqual(self.state(off=off), "miss", name)
            self.assertEqual(self.state(off=off), "compact-hit", name)
        self.assertEqual(len(seen), len(switches) + 1)
        self.assertEqual(self.state(), "compact-hit")

    def test_the_runner_hands_them_to_both_names(self) -> None:
        run = (
            Path(resource_view.__file__).parents[1] / "app-runner" / "run.py"
        ).read_text()
        self.assertIn(
            "base_layer_cache_info['key'], base_layer_cache_info, resource_view.switched_off())",
            run,
        )
        self.assertIn(
            "key_args.update(dict.fromkeys(resource_view.switched_off(), 'off'))", run
        )
        # the runner sets three of them itself, before it asks
        last = max(
            run.index(f"resource_view.{n} = not")
            for n in ("MODULE_DIRS_ON", "ASSET_DATA_ON", "INROOT_LINKS_ON")
        )
        self.assertLess(last, run.index("resource_view.switched_off()"))


if __name__ == "__main__":
    unittest.main()
