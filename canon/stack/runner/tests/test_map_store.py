"""The maps every phone of a machine starts with (tools/frostline_map_store.py): what a copy may hold, who gives it and who gets it, and that
nothing of one app comes to another through it. MEASURED before it: each app's first map waited 8 to 12 s for its own 50 MB from Apple.
Run: python3 -m unittest canon/stack/runner/tests/test_map_store.py"""

from __future__ import annotations

import argparse
import ast
import json
import os
import plistlib
import re
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

ROOT = Path(__file__).resolve().parents[4]
TOOLS = ROOT / "canon/stack/tools"
sys.path[:0] = [str(TOOLS), str(Path(__file__).resolve().parent)]

import frostline_map_store as maps  # noqa: E402
import test_held_caches as held  # noqa: E402
from _names import guest_helper_ns  # noqa: E402

RUNTIME = "ab" * 32
GEO = Path("Library/Caches/GeoServices")
SEEN = "/Volumes/SystemRoot"  # where a process of the phone sees a file of the machine
NEW = {
    "map_store_seed",
    "map_fill",
    "map_fill_device",
    "LAUNCHD_JOB_FILES",
}


def runner() -> dict[str, Any]:
    """run.py's functions that a home's caches go through, from its source"""
    names = held.RUNNER | NEW
    body = [
        n
        for n in ast.parse(held.RUN_PY.read_text()).body
        if (isinstance(n, (ast.FunctionDef, ast.ClassDef)) and n.name in names)
        or (
            isinstance(n, ast.Assign)
            and any(
                getattr(t, "id", "") in names
                or getattr(t, "id", "").startswith("DEVICE_CACHE")
                for t in n.targets
            )
        )
    ]
    ns = {
        **guest_helper_ns(),
        "json": json,
        "plistlib": plistlib,
        "time": time,
        "threading": threading,
        "importlib": held.importlib,
        "re": re,
        "sys": sys,
        "PROVIDER_ENTRYPOINT": held.RUN_PY,
    }
    exec(compile(ast.Module(body=body, type_ignores=[]), "run.py", "exec"), ns)
    return ns


def publish(folder: Path, protected: Path, runtime: str) -> dict[str, object]:
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        return maps.publish(fd, protected, runtime)
    finally:
        os.close(fd)


def put(path: Path, data: bytes = b"x", age: float = 100) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    then = time.time() - age
    os.utime(path, (then, then))
    return path


def fetched(top: Path, age: float = 100, icon: bytes = b"icons") -> Path:
    """a GeoServices folder as geod leaves it on a phone: the set, and what else lies there"""
    geo = top / "GeoServices"
    for name in maps.LISTS:
        put(geo / name, b"of " + name.encode(), age)
    put(geo / "Resources/Default_Icons-7@3x.icondatapack", icon, age)
    put(geo / "Resources/default-3@3x.styl", b"style", age)
    put(geo / "Resources/.half-1.new-2", b"half", age)
    put(geo / "RegionalResources/Lisbon_Transit-1@3x.icondatapack", b"a place", age)
    put(geo / "DirectReadConfigStore.plist", b"this phone's", age)
    put(geo / "Vault/MapTiles.sqlitedb", b"tiles", age)
    return geo


class Case(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name).resolve()
        self.protected = self.d / "protected"

    def home(self, name: str) -> Path:
        users = self.d / name / "Users/runner"
        users.mkdir(parents=True)
        return users


class Copy(Case):
    """what a phone without an app fetched, as the copy of the machine"""

    def test_only_apples_own_files_by_name(self) -> None:
        what = publish(fetched(self.d), self.protected, RUNTIME)
        kept = maps.current(self.protected, RUNTIME)
        assert kept is not None
        self.assertEqual(
            sorted(str(p.relative_to(kept)) for p in kept.rglob("*") if p.is_file()),
            [
                "ActiveTileGroup.pbd",
                "ResourceManifest.pbd",
                "Resources/Default_Icons-7@3x.icondatapack",
                "Resources/default-3@3x.styl",
                "SearchAttribution.pbd",
            ],
            "nothing of a place, of the phone or half written",
        )
        self.assertEqual(what["files"], 5)
        self.assertEqual(
            {oct(p.stat().st_mode & 0o777) for p in kept.rglob("*") if p.is_file()},
            {"0o400"},
        )
        self.assertIsNone(maps.current(self.protected, "cd" * 32), "another iOS")

    def test_what_is_not_whole_is_not_kept(self) -> None:
        for case, spoil in {
            "the list of what is where": lambda g: (g / "ActiveTileGroup.pbd").unlink(),
            "the manifest": lambda g: (g / "ResourceManifest.pbd").unlink(),
            "an empty file": lambda g: (g / "Resources/default-3@3x.styl").write_bytes(
                b""
            ),
            "a link": lambda g: (g / "Resources/x.png").symlink_to("/etc/hostname"),
            "a folder": lambda g: (g / "Resources/more").mkdir(),
            "a strange name": lambda g: put(g / "Resources/a b"),
            "no resources": lambda g: [p.unlink() for p in (g / "Resources").iterdir()],
            "nothing": lambda g: held.shutil.rmtree(g),
        }.items():
            with self.subTest(case):
                geo = fetched(self.d / case.replace(" ", "-"))
                spoil(geo)
                with self.assertRaises((maps.NotWhole, OSError)):
                    publish(geo, self.protected, RUNTIME)
                self.assertIsNone(maps.current(self.protected, RUNTIME))
                self.assertEqual(
                    os.listdir(maps.home(self.protected, RUNTIME)), [], "nothing half"
                )

    def test_a_new_copy_leaves_the_one_that_running_phones_have_links_into(
        self,
    ) -> None:
        seen = []
        for icon in (b"1", b"2", b"3"):
            publish(fetched(self.d / icon.decode(), icon=icon), self.protected, RUNTIME)
            seen.append(maps.current(self.protected, RUNTIME))
        self.assertEqual(len(set(seen)), 3)
        self.assertEqual([p.is_dir() for p in seen if p], [False, True, True])

    def test_nothing_else_is_left_behind(self) -> None:
        """MEASURED 12-26: a copy whose folders had lost their write bit stayed after the third fetch, without its complete.json, for good"""
        publish(fetched(self.d / "1"), self.protected, RUNTIME)
        old = maps.copies(self.protected, RUNTIME)[0]
        for folder in (old / "GeoServices/Resources", old / "GeoServices"):
            folder.chmod(0o500)
        put(old.parent / ".new-1/GeoServices/Resources/default-3@3x.styl")
        for n in "23":
            publish(fetched(self.d / n), self.protected, RUNTIME)
        self.assertEqual(
            {p.name for p in old.parent.iterdir()},
            {p.name for p in maps.copies(self.protected, RUNTIME)},
        )
        self.assertFalse(old.exists())

    def test_an_old_copy_is_used_and_fetched_anew_by_the_next_setup(self) -> None:
        self.assertFalse(maps.fresh(self.protected, RUNTIME))
        publish(fetched(self.d), self.protected, RUNTIME)
        self.assertTrue(maps.fresh(self.protected, RUNTIME))
        done = maps.copies(self.protected, RUNTIME)[0] / maps.DONE
        then = time.time() - (maps.DAYS + 1) * 86400
        os.utime(done, (then, then))
        self.assertTrue(
            maps.fresh(self.protected, RUNTIME),
            "by its text, not by the times of the files",
        )
        done.write_text(json.dumps({"fetched": then}))
        self.assertFalse(maps.fresh(self.protected, RUNTIME))
        self.assertIsNotNone(maps.current(self.protected, RUNTIME))


class Start(Case):
    """a phone's new home gets the copy before the app's own caches"""

    def setUp(self) -> None:
        super().setUp()
        self.r = runner()
        publish(fetched(self.d / "fill"), self.protected, RUNTIME)
        kept = maps.current(self.protected, RUNTIME)
        assert kept is not None
        self.base = kept
        then = {"fetched": time.time() - 1000}
        (kept.parent / maps.DONE).write_text(json.dumps(then))

    def files(self, folder: Path) -> dict[str, bytes | str]:
        return {
            str(p.relative_to(folder)): os.readlink(p)
            if p.is_symlink()
            else p.read_bytes()
            for p in folder.rglob("*")
            if p.is_symlink() or p.is_file()
        }

    def test_a_new_app_starts_with_them(self) -> None:
        users = self.home("p")
        out = self.r["geo_caches"](users, self.d / "app/geo-cache", base=self.base)
        self.assertEqual((out["maps"], out["GeoServices"]), (2, 0))
        got = self.files(users / GEO)
        icon = "Resources/Default_Icons-7@3x.icondatapack"
        self.assertEqual(got[icon], f"{SEEN}{self.base}/{icon}")
        self.assertEqual(got["ActiveTileGroup.pbd"], b"of ActiveTileGroup.pbd")
        self.assertEqual(len(got), 5)
        self.assertTrue(
            os.access(users / GEO / "ActiveTileGroup.pbd", os.W_OK), "geod renews it"
        )
        without = self.home("q")
        self.r["geo_caches"](without, self.d / "app/geo-cache")
        self.assertEqual(self.files(without), {}, "no copy, no folder")

    def test_nothing_of_one_app_reaches_another(self) -> None:
        first, cache = self.home("p"), self.d / "one/geo-cache"
        self.r["geo_caches"](first, cache, base=self.base)
        put(first / GEO / "RegionalResources/Lisbon-1@3x.png", b"where it looked")
        put(first / GEO / "Resources/new-9@3x.styl", b"fetched later")
        self.r["geo_caches"](first, cache, seed=False)
        kept = self.files(cache / "GeoServices")
        self.assertIn("RegionalResources/Lisbon-1@3x.png", kept)
        self.assertNotIn(
            "Resources/default-3@3x.styl", kept, "a link is not the app's to keep"
        )
        before = self.files(self.base)
        other = self.home("q")
        self.r["geo_caches"](other, self.d / "two/geo-cache", base=self.base)
        self.assertEqual(
            set(self.files(other / GEO)) & {n for n in kept if "/" in n}, set()
        )
        self.assertEqual(self.files(self.base), before)

    def test_what_apple_changed_since_stays_with_the_app_that_has_it(self) -> None:
        cache = self.d / "app/geo-cache"
        for name in maps.LISTS[:2]:
            put(cache / "GeoServices" / name, b"later", age=10)
        put(cache / "GeoServices/Resources/new-9@3x.styl", b"new", age=10)
        users = self.home("p")
        self.r["geo_caches"](users, cache, base=self.base)
        got = self.files(users / GEO)
        self.assertEqual(got["ActiveTileGroup.pbd"], b"later")
        self.assertEqual(got["Resources/new-9@3x.styl"], b"new")
        self.assertIn("Resources/default-3@3x.styl", got)

        for name in maps.LISTS[
            :2
        ]:  # and the other way round: an app not started for long
            put(cache / "GeoServices" / name, b"long ago", age=5000)
        again = self.home("q")
        self.r["geo_caches"](again, cache, base=self.base)
        got = self.files(again / GEO)
        self.assertEqual(
            {got[n] for n in maps.LISTS}, {b"of " + n.encode() for n in maps.LISTS}
        )

    def test_styles_from_before_the_copy_stay_out_of_the_phones_memory(self) -> None:
        """an app that showed maps before the machine had a copy, or while it had an older one, keeps some 46 MB of its own"""
        cache = self.d / "app/geo-cache"
        for name in maps.LISTS:
            put(cache / "GeoServices" / name, b"long ago", age=5000)
        put(cache / "GeoServices/Resources/old-6@3x.styl", b"old", age=5000)
        put(cache / "GeoServices/Resources/later-1@3x.png", b"later", age=10)
        put(cache / "GeoServices/RegionalResources/a-1@3x.png", b"a place", age=5000)
        users = self.home("p")
        self.r["geo_caches"](users, cache, base=self.base)
        got = self.files(users / GEO)
        self.assertNotIn("Resources/old-6@3x.styl", got)
        self.assertEqual(got["Resources/later-1@3x.png"], b"later")
        self.assertEqual(got["RegionalResources/a-1@3x.png"], b"a place")
        self.assertTrue((cache / "GeoServices/Resources/old-6@3x.styl").exists())
        without = self.home("q")
        self.r["geo_caches"](without, cache)
        self.assertIn("Resources/old-6@3x.styl", self.files(without / GEO))

    def test_the_styles_folder_is_mounted_only_without_a_copy(self) -> None:
        """mounted, the links would be written into the app's own store"""
        store, users = self.d / "appdata/d1/com.a", self.home("p")
        store.mkdir(parents=True)
        for kept, keys in ((self.base, ["trustd"]), (None, ["trustd", "GeoServices"])):
            asked: list[Any] = []
            self.r["hold_caches"] = lambda *a, asked=asked: asked.extend(a[5]) or {}
            self.r["fl_switch"] = lambda _name: "1"
            args = argparse.Namespace(
                app_data_store=store, map_store=kept, standby_claim=False
            )
            self.r["app_data_restore"] = lambda *_a, **_k: {"restore": "none"}
            self.r["restore_saved"](
                args, {}, mock.MagicMock(), self.d / "p", users, set(), store / "geo-cache"
            )
            self.assertEqual(asked, keys)

    def test_a_saved_home_never_brings_its_links_back(self) -> None:
        store = self.d / "appdata/d1/com.a"
        old = store / "home" / GEO / "Resources"
        old.mkdir(parents=True)
        (old / "gone-1.png").symlink_to(SEEN + "/an/older/copy/gone-1.png")
        put(store / "home/Documents/note", b"mine")
        prefix = self.d / "p"
        users = self.home("p")
        (prefix / "note").touch()
        args = argparse.Namespace(
            app_data_store=store, map_store=self.base, standby_claim=False
        )
        self.r["guest_root"] = lambda _p: prefix
        record: dict[str, Any] = {}
        self.r["restore_saved"](
            args, record, None, prefix, users, set(), store / "geo-cache"
        )
        self.assertEqual(record["app_data"]["restore"], "restored", record)
        self.assertFalse(record["app_data"].get("refused"), record)
        self.assertEqual((users / "Documents/note").read_bytes(), b"mine")
        self.assertEqual(
            sorted(os.listdir(users / GEO / "Resources")),
            ["Default_Icons-7@3x.icondatapack", "default-3@3x.styl"],
        )

    def test_a_copy_that_cannot_be_read_costs_nothing_but_time(self) -> None:
        cache = self.d / "app/geo-cache"
        put(cache / "GeoServices/ActiveTileGroup.pbd", b"own")
        users = self.home("p")
        out = self.r["geo_caches"](users, cache, base=self.d / "nowhere")
        self.assertIn("error", out["maps"])
        self.assertEqual((users / GEO / "ActiveTileGroup.pbd").read_bytes(), b"own")

    def test_a_file_that_nobody_may_read_is_opened_again(self) -> None:
        """whatever its mode and its times say: they are not what the copy is worth"""
        icon = self.base / "Resources/default-3@3x.styl"
        for path in (icon, self.base / "ActiveTileGroup.pbd"):
            path.chmod(0)
            os.utime(path, (time.time() + 9e6, time.time() + 9e6))
        cache = self.d / "app/geo-cache"
        put(cache / "GeoServices/ActiveTileGroup.pbd", b"later", age=10)
        users = self.home("p")
        out = self.r["geo_caches"](users, cache, base=self.base)
        self.assertEqual(out["maps"], 2)
        self.assertTrue(os.access(icon, os.R_OK))
        self.assertEqual((users / GEO / "ActiveTileGroup.pbd").read_bytes(), b"later")

    def test_every_way_into_a_home_gives_them(self) -> None:
        """a start, a warm phone with its app's home, a claimed phone and a cleared app: geo_caches(seed) with the copy each time"""
        calls = re.findall(
            r"geo_caches\((?!users, cache_dir, seed=True)([^\n]*)",
            held.RUN_PY.read_text(),
        )
        seeds = [c for c in calls if "seed=False" not in c]
        self.assertEqual(len(seeds), 4, seeds)
        for call in seeds:
            self.assertIn("base=", call)
        # and a claimed phone's saved home leaves its old links out, as a start's does (test_a_saved_home_never_brings_its_links_back)
        claimed = held.RUN_PY.read_text().split(
            "app_data_restore(standby_seed, Path(store), "
        )[1]
        self.assertIn(
            "held=[HELD_CACHES['GeoServices'][1]] if args.map_store else [])",
            claimed.split("claim_mark(")[0],
        )


class Fill(Case):
    """the phone without an app that fetches them"""

    def test_it_answers_when_the_last_list_is_kept(self) -> None:
        r, users, cache = runner(), self.home("p"), self.d / "control/geo-cache"
        control = cache.parent
        control.mkdir()

        def geod() -> None:
            time.sleep(0.3)
            geo = fetched(users / "Library/Caches", age=0)
            os.utime(geo / "ResourceManifest.pbd")

        worker = threading.Thread(target=geod)
        worker.start()
        r["map_fill"](users, cache, control, RUNTIME, seconds=20)
        worker.join()
        said = json.loads((control / "map-fill.json").read_text())
        self.assertTrue(said["ok"], said)
        self.assertEqual(said["runtime"], RUNTIME)
        publish(cache / "GeoServices", self.protected, said["runtime"])
        self.assertIsNotNone(maps.current(self.protected, RUNTIME))

    def test_without_a_way_to_apple_it_ends_early_and_says_so(self) -> None:
        r, control = runner(), self.d / "control"
        control.mkdir()
        t = time.monotonic()
        out = r["map_fill"](
            self.home("p"), control / "geo-cache", control, RUNTIME, 30, first=1
        )
        self.assertFalse(out["ok"])
        self.assertLess(time.monotonic() - t, 5)

    def test_its_daemons_know_the_screen(self) -> None:
        """MEASURED: without it geod fetched every icon at 1x, and an app's phone fetched them all again"""
        screen = {"app": 3, "display_px": [1206, 2622]}
        env, tags = runner()["map_fill_device"]({"A": "1"}, "lsd", screen)
        self.assertEqual(
            env,
            {
                "A": "1",
                "SIMULATOR_MAINSCREEN_WIDTH": "1206",
                "SIMULATOR_MAINSCREEN_HEIGHT": "2622",
                "SIMULATOR_MAINSCREEN_SCALE": "3",
            },
        )
        self.assertEqual(tags, "lsd,mapspushd,geod,configd_sim")


class Flags(Case):
    """what launch.py tells the runner"""

    def setUp(self) -> None:
        super().setUp()
        source = ast.parse((ROOT / "canon/stack/runner/launch.py").read_text())
        ns: dict[str, Any] = {"Path": Path, "os": os}
        wanted = {"geo_cache_flags", "map_flags", "MAP_FILL_JOB"}
        body = [
            n
            for n in source.body
            if getattr(n, "name", None) in wanted
            or (
                isinstance(n, ast.Assign)
                and any(getattr(t, "id", "") in wanted for t in n.targets)
            )
        ]
        exec(compile(ast.Module(body, []), "launch.py", "exec"), ns)
        self.launch = SimpleNamespace(**ns)

    def flags(self, geo: list[str], env: dict[str, str], scale: str = "3") -> list[str]:
        return self.launch.map_flags(self.protected, RUNTIME, geo, env, scale)

    def test_a_phone_with_caches_of_its_own_gets_the_copy_that_is_there(self) -> None:
        geo = ["--geo-cache-dir", "/x"]
        self.assertEqual(self.flags(geo, {}), [])
        publish(fetched(self.d), self.protected, RUNTIME)
        kept = str(maps.current(self.protected, RUNTIME))
        self.assertEqual(self.flags(geo, {}), ["--map-store", kept])
        self.assertEqual(self.flags([], {}), [], "a build device")
        self.assertEqual(self.flags(geo, {"FROSTLINE_MAP_STORE": "0"}), [])
        self.assertEqual(self.flags(geo, {}, "2"), [], "an iPad has other icons")

    def test_the_phone_that_fetches_them_starts_empty(self) -> None:
        publish(fetched(self.d), self.protected, RUNTIME)
        env = {"FROSTLINE_MAP_FILL": "1"}
        geo = self.launch.geo_cache_flags("/s", "r1", False, env)
        self.assertEqual(geo, ["--geo-cache-dir", "/s/control/r1/geo-cache"])
        self.assertEqual(self.flags(geo, env), ["--map-fill"])

    def test_its_job_is_found_in_the_file_apple_gave_it(self) -> None:
        self.assertEqual(
            runner()["LAUNCHD_JOB_FILES"][self.launch.MAP_FILL_JOB],
            "com.apple.Maps.pushdaemon",
        )
        source = (ROOT / "canon/stack/runner/launch.py").read_text()
        self.assertIn("        jobs = jobs + [MAP_FILL_JOB]\n", source)


class Core(Case):
    """`_prewarm --maps`: the phone, what it brought, and its end"""

    def fill(self, said: dict[str, Any] | None, up: dict[str, Any]) -> dict[str, Any]:
        env = {"FROSTLINE_HOME": str(TOOLS.parent), "FROSTLINE_STATE": str(self.d)}
        with mock.patch.dict(os.environ, env):
            import frostline_core as core

        run = self.d / "launch/r/r1"
        run.mkdir(parents=True)
        control = self.d / "control/r1"
        fetched(control / "geo-cache")
        if said is not None:
            put(control / "map-fill.json", json.dumps(said).encode())
        named: dict[str, Any] = {}

        def started(me: list[str], *argv: str, **kw: Any) -> dict[str, Any]:  # noqa: ANN401
            named.update(
                id=argv[argv.index("--name") + 1], argv=argv, env=kw["env"], me=me
            )
            return up

        with (
            mock.patch.object(core, "_prewarm_up", side_effect=started),
            mock.patch.object(core.SS, "read", side_effect=lambda _d: named),
            mock.patch.object(core, "own_app_run", return_value=run),
            mock.patch.object(core, "R", self.d),
            mock.patch.dict(os.environ, {"FROSTLINE_STATE": str(self.d)}),
            mock.patch.object(core, "LS_LOCK", self.d / "lock"),
            mock.patch.object(core, "MAP_FILL_S", 1),
            mock.patch.object(core, "CFG", SimpleNamespace(protected=self.protected)),
            mock.patch.object(core, "down_own", return_value=["true"]) as down,
        ):
            out = core._map_fill("/apps/Preferences.app", None, 5)
        self.assertEqual(down.call_args[0][1], named["id"], "its own phone goes")
        self.assertIn("--standby", named["argv"], "no app is started")
        self.assertEqual(named["env"]["FROSTLINE_MAP_FILL"], "1")
        self.assertEqual(named["me"][-1], core.LS_DEVICE)
        return out

    def test_what_it_brought_is_kept(self) -> None:
        out = self.fill({"ok": True, "runtime": RUNTIME}, {"ok": True})
        self.assertEqual((out["ok"], out["files"]), (True, 5))
        self.assertIsNotNone(maps.current(self.protected, RUNTIME))

    def test_what_did_not_come_is_said(self) -> None:
        for name, said, up in (
            ("within 1 s: no answer", None, {"ok": True}),
            ("20 s", {"ok": False, "last": "x", "seconds": 20.4}, {"ok": True}),
            ("no memory", None, {"ok": False, "message": "no memory"}),
        ):
            with self.subTest(name):
                self.d = self.d / name.replace(" ", "")
                out = self.fill(said, up)
                self.assertFalse(out["ok"])
                self.assertIn(name, out["message"])
                self.assertIsNone(maps.current(self.protected, RUNTIME))


class Setup(Case):
    """frostline setup says it before it asks Apple for anything"""

    def run_it(
        self, *, asked: bool, there: bool, receipt: bool = True, **flags: bool
    ) -> tuple[Any, Any]:
        import frostline_setup as S

        layer = self.d / "runtimes" / "r"
        put(layer / "RuntimeRoot/Applications" / S.PROBES[0] / "Info.plist")
        if receipt:
            put(layer / "receipt.json", b"{}")
        a = argparse.Namespace(
            cache_dir=str(self.d), maps=asked, no_prewarm=False, import_image=None
        )
        vars(a).update(flags)
        said = {"ok": True, "bytes": 45_000_000, "seconds": 11.0}
        ui = mock.MagicMock()
        done = SimpleNamespace(stdout=json.dumps(said) + "\n", stderr="")
        with (
            mock.patch.dict(os.environ, {"FROSTLINE_HOME": "/kit"}),
            mock.patch.object(S, "layer_dir", return_value=layer),
            mock.patch.object(maps, "fresh", return_value=there),
            mock.patch.object(S.subprocess, "run", return_value=done) as ran,
        ):
            out = S.first_maps(a, ui, S.DEFAULT_KEY)
        self.assertEqual(bool(ran.call_count), "skipped" not in out)
        if ran.call_count:
            self.assertRegex(ui.stage.call_args[0][0], r"about \d+ MB")
            self.assertIn("--maps", ran.call_args[0][0])
        return out, ran

    def test_once_and_again_only_when_asked(self) -> None:
        self.assertTrue(self.run_it(asked=False, there=False)[0]["ok"])
        self.assertIn("skipped", self.run_it(asked=False, there=True)[0])
        self.assertTrue(self.run_it(asked=True, there=True)[0]["ok"])

    def test_the_switch_that_no_phone_uses_them_with_stops_the_fetch_too(self) -> None:
        with mock.patch.dict(os.environ, {"FROSTLINE_MAP_STORE": "0"}):
            self.assertIn("skipped", self.run_it(asked=False, there=False)[0])
            self.assertTrue(self.run_it(asked=True, there=False)[0]["ok"])

    def test_an_ios_without_its_receipt_does_not_end_the_setup(self) -> None:
        self.assertIn(
            "skipped", self.run_it(asked=False, there=False, receipt=False)[0]
        )

    def test_a_setup_that_ends_well_gets_them(self) -> None:
        text = (TOOLS / "frostline_setup.py").read_text()
        self.assertEqual(text.count("res['maps'] = first_maps(a, ui, key)"), 1)

    def test_not_on_a_machine_that_lives_for_one_run(self) -> None:
        for flags in ({"no_prewarm": True}, {"import_image": True}):
            self.assertIn("skipped", self.run_it(asked=False, there=False, **flags)[0])


if __name__ == "__main__":
    unittest.main()
