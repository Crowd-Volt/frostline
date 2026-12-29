"""Each app keeps its own map and trust caches (geod's GeoServices and com.apple.geod caches, trustd's valid database) on each
device, inside its own saved-data store (appdata.geo_cache): the launch environment names the app's own folder, the runner seeds
and saves only that folder, the old device-wide STATE/appdata/<device>/.frostline-geo is never read, and the store's recorded
size counts the caches. A device launch without saved data (a test, --ephemeral, a standby before its claim) gets an empty
throwaway of its own in its control folder, removed when the launch ends.
Run: python3 -m unittest canon/stack/tools/tests/test_app_caches.py"""

import argparse
import ast
import contextlib
import errno
import json
import os
import secrets
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from _names import RUNNER_PY
from _scratch import run_folder_tmp, scratch_dir

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import appdata  # noqa: E402

run_folder_tmp()  # the runner opens a home beneath its device run folder, as in production

_kit = tempfile.TemporaryDirectory()
os.environ.setdefault("FROSTLINE_HOME", _kit.name)
os.environ.setdefault("FROSTLINE_STATE", _kit.name)


def _runner(names: set[str]) -> dict:
    """the runner's functions NAMES (and its DEVICE_CACHE*, APP_GEO_CACHE and _GDIR values), from its run.py source"""
    src = HERE.parents[3] / RUNNER_PY
    tree = ast.parse(src.read_text())
    body: list[ast.stmt] = [
        n
        for n in tree.body
        if (isinstance(n, ast.FunctionDef) and n.name in names)
        or (
            isinstance(n, ast.Assign)
            and any(
                getattr(t, "id", "").startswith(
                    ("DEVICE_CACHE", "APP_GEO_CACHE", "_GDIR")
                )
                for t in n.targets
            )
        )
    ]
    ns = {
        "os": os,
        "shutil": shutil,
        "time": time,
        "Path": Path,
        "contextlib": contextlib,
        "sqlite3": sqlite3,
        "stat": stat,
        "secrets": secrets,
        "errno": errno,
        "sys": sys,
    }
    exec(compile(ast.Module(body=body, type_ignores=[]), str(src), "exec"), ns)
    return ns


GEO = {
    "geo_caches",
    "geo_cache_dir",
    "fl_switch",
    "device_cache_merge",
    "_guest_cache_dir",
    "_stat_at",
    "_copy_fd",
    "_write_all",
    "_sig",
    "_same_entry",
    "_cost",
    "_cache_use",
    "guest_dir",
    "guest_root",
    "_guest_cache_refused",
    "claim_geo_cache",
}


def _put(path: Path, data: bytes, age: float = 100) -> None:
    """a file written AGE seconds ago (the runner leaves one written in the last 2 s for its next pass)"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    os.utime(path, (time.time() - age, time.time() - age))


def _clear_env(case: unittest.TestCase, *names: str) -> None:
    """NAMES out of the environment for CASE (the caller's own values come back after it)"""
    for name in names:
        if name in os.environ:
            case.addCleanup(os.environ.__setitem__, name, os.environ.pop(name))


def _home_files(users: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(users)): p.read_bytes()
        for p in users.rglob("*")
        if p.is_file()
    }


class LaunchEnvironment(unittest.TestCase):
    """up_effects.start_supervisor names FROSTLINE_GEO_CACHE_DIR, the runner's --geo-cache-dir, inside the app's own store"""

    def setUp(self) -> None:
        _clear_env(
            self,
            "FROSTLINE_GEO_CACHE_DIR",
            "FROSTLINE_DEVICE_DATA",
            "FROSTLINE_APP_DATA_STORE",
            "FROSTLINE_LAUNCH_SECRETS",
            "FROSTLINE_APP_DATA",
            "FROSTLINE_STANDBY_STORE",
        )
        self.d = Path(scratch_dir(self.addCleanup))

    def env(
        self,
        store: Path | None,
        *,
        device: str = "d1",
        overlay: object = None,
        standby: str | None = None,
    ) -> dict[str, str]:
        """the environment the supervisor of a launch with STORE on DEVICE starts with"""
        from frostline_commands import up_effects

        run = self.d / "run"
        run.mkdir(exist_ok=True)
        seen: dict[str, str] = {}

        class Started(Exception):
            pass

        def popen(argv: list[str], *, env: dict[str, str], **_kw: object) -> None:
            seen.update(env)
            raise Started()

        host = mock.Mock(
            DEVICE=device,
            BG_DEVICE="bg",
            LS_DEVICE="ls",
            entry_file=str(self.d / "frostline.py"),
        )
        host.APP_DATA = self.d / "appdata"
        host.app_data_key.return_value = device
        host.app_data_store = lambda bundle_id, variant="": (
            host.APP_DATA / device / bundle_id
        )
        host._webgl_saved.return_value = ""
        host._bg_processes.return_value = []
        host._bg_freeze.return_value = None
        host._cache_launch_warning.return_value = None
        host._publish_launch_secrets.return_value = (None, 0)
        session = {
            "id": "s1",
            "app_data": {"store": str(store)} if store else None,
            "app": {"bundle_id": standby or "com.a"},
        }
        staged = mock.Mock(session=session, sid="s1", run=run, launch_secrets_file=None)
        intent = mock.Mock(overlay_source=None, overlay_expected=overlay, replayed={})
        reservation = mock.Mock(
            lock_fd=os.open(os.devnull, os.O_RDONLY), host_fd=None, bg_stopped=None
        )
        self.addCleanup(os.close, reservation.lock_fd)
        with (
            mock.patch.object(up_effects.subprocess, "Popen", popen),
            contextlib.suppress(Started),
        ):
            up_effects.start_supervisor(
                argparse.Namespace(no_wait=True, standby=bool(standby)),
                host,
                intent,
                reservation,
                staged,
            )
        # only the cache variables: a failure message never prints the rest of the caller's environment
        return {
            k: v
            for k, v in seen.items()
            if k
            in (
                "FROSTLINE_GEO_CACHE_DIR",
                "FROSTLINE_DEVICE_DATA",
                "FROSTLINE_STANDBY_STORE",
            )
        }

    def test_a_warm_phone_is_named_what_its_app_saved_and_no_other_start_is(
        self,
    ) -> None:
        store = self.d / "appdata/d1/com.a"
        plain = {"FROSTLINE_DEVICE_DATA": str(self.d / "appdata/d1")}
        self.assertEqual(self.env(None, standby="com.a"), plain)  # it saved nothing
        for home in ("home", "home.old"):  # .old: a save was cut short
            (store / home).mkdir(parents=True)
            self.assertEqual(
                self.env(None, standby="com.a"),
                {**plain, "FROSTLINE_STANDBY_STORE": str(store)},
            )
            shutil.rmtree(store)
        (store / "home").mkdir(parents=True)
        self.assertEqual(self.env(None, standby="com.b"), plain)
        self.assertEqual(self.env(None), plain)  # no warm phone: an app without data
        self.assertEqual(self.env(None, standby="com.a", overlay=object()), {})
        self.assertEqual(self.env(None, standby="com.a", device="bg"), {})
        with mock.patch.dict(os.environ, {"FROSTLINE_APP_DATA": "off"}):
            self.assertEqual(self.env(None, standby="com.a"), plain)
        with mock.patch.dict(os.environ, {"FROSTLINE_STANDBY_STORE": "/other"}):
            self.assertEqual(self.env(None), plain)  # never the caller's word

    def test_two_apps_on_one_device_are_named_their_own_cache_folders(self) -> None:
        device = self.d / "appdata/d1"
        a, b = device / "com.a", device / "com.b"
        env_a = self.env(a)
        cache_a = Path(env_a["FROSTLINE_GEO_CACHE_DIR"])
        _put(cache_a / "trustd/valid.sqlite3", b"from a")  # what app A's launch saved
        _put(device / ".frostline-geo/trustd/valid.sqlite3", b"old device copy")
        cache_b = Path(self.env(b)["FROSTLINE_GEO_CACHE_DIR"])
        self.assertEqual(cache_b, b / "geo-cache")
        self.assertFalse(
            cache_b.is_relative_to(cache_a) or cache_a.is_relative_to(cache_b)
        )
        self.assertFalse((cache_b / "trustd/valid.sqlite3").exists())
        # app A's next launch is named the same folder, with what it saved
        again = Path(self.env(a)["FROSTLINE_GEO_CACHE_DIR"])
        self.assertEqual(
            (again, (again / "trustd/valid.sqlite3").read_bytes()),
            (a / "geo-cache", b"from a"),
        )
        self.assertEqual(
            env_a["FROSTLINE_DEVICE_DATA"], str(device)
        )  # the device's Indium cache folder is the device's

    def test_a_launch_never_hands_on_or_touches_the_device_s_old_shared_copy(
        self,
    ) -> None:
        device = self.d / "appdata/d1"
        _put(device / ".frostline-geo/trustd/valid.sqlite3", b"old device copy")
        cache = Path(self.env(device / "com.a")["FROSTLINE_GEO_CACHE_DIR"])
        self.assertFalse(cache.exists() and any(cache.rglob("*")))  # starts empty
        # retired at the device's next down or gc pass (OldDeviceCache), not by a launch
        self.assertTrue((device / ".frostline-geo/trustd/valid.sqlite3").is_file())

    def test_no_store_cache_without_a_store_and_no_cache_on_an_overlay_or_a_build_device(
        self,
    ) -> None:
        store = self.d / "appdata/d1/com.a"
        # a test, an ephemeral launch, a standby before its claim: no store's folder (launch.py gives a throwaway: Throwaway)
        self.assertEqual(
            self.env(None), {"FROSTLINE_DEVICE_DATA": str(self.d / "appdata/d1")}
        )
        self.assertEqual(
            self.env(store, overlay=object()), {}
        )  # no FROSTLINE_DEVICE_DATA: launch.py gives no throwaway
        for device in ("bg", "ls"):
            self.assertEqual(self.env(store, device=device), {})


class RunnerSeedAndSave(unittest.TestCase):
    """the runner's geo_caches, seeded from and saved to the folder geo_cache_dir names for the launch"""

    def setUp(self) -> None:
        _clear_env(self, "FROSTLINE_GEO_DEVICE_CACHE")
        self.addCleanup(os.environ.pop, "FROSTLINE_GEO_DEVICE_CACHE", None)
        self.d = Path(scratch_dir(self.addCleanup))
        self.r = _runner(GEO)
        self.device = self.d / "appdata/d1"

    def args(self, bundle: str, **extra: object) -> argparse.Namespace:
        """a launch of BUNDLE on d1, as frostline starts the runner"""
        store = self.device / bundle
        return argparse.Namespace(
            app_data_store=store,
            geo_cache_dir=appdata.geo_cache(store),
            dev_overlay_snapshot=None,
            **extra,
        )

    def home(self, name: str) -> Path:
        users = self.d / name / "Users/runner"
        users.mkdir(parents=True)
        return users

    def test_an_app_is_seeded_only_from_its_own_cache(self) -> None:
        geo_caches, geo_cache_dir = self.r["geo_caches"], self.r["geo_cache_dir"]
        first = self.home("pa")
        _put(first / "private/var/protected/trustd/valid.sqlite3", b"a-valid")
        _put(first / "Library/Caches/GeoServices/ActiveTileGroup.pbd", b"a-tiles")
        geo_caches(
            first, geo_cache_dir(self.args("com.a")), seed=False
        )  # the end of app A's launch
        self.assertEqual(
            (self.device / "com.a/geo-cache/trustd/valid.sqlite3").read_bytes(),
            b"a-valid",
        )
        other = self.home("pb")
        geo_caches(
            other, geo_cache_dir(self.args("com.b"))
        )  # app B's launch on the same device
        self.assertEqual(_home_files(other), {})
        again = self.home("pa2")
        geo_caches(again, geo_cache_dir(self.args("com.a")))  # app A's next launch
        self.assertEqual(
            _home_files(again),
            {
                "private/var/protected/trustd/valid.sqlite3": b"a-valid",
                "Library/Caches/GeoServices/ActiveTileGroup.pbd": b"a-tiles",
            },
        )

    def test_the_old_device_wide_folder_is_never_read(self) -> None:
        geo_caches, geo_cache_dir = self.r["geo_caches"], self.r["geo_cache_dir"]
        _put(self.device / ".frostline-geo/trustd/valid.sqlite3", b"old")
        _put(self.device / ".frostline-geo/GeoServices/ActiveTileGroup.pbd", b"old")
        # a launch named only its store (no --geo-cache-dir) keeps no cache: never the folder beside the store
        self.assertIsNone(
            geo_cache_dir(
                argparse.Namespace(
                    app_data_store=self.device / "com.a", geo_cache_dir=None
                )
            )
        )
        users = self.home("pa")
        out = geo_caches(users, geo_cache_dir(self.args("com.a")))
        self.assertEqual(set(out.values()), {"none"})
        self.assertEqual(_home_files(users), {})
        geo_caches(users, geo_cache_dir(self.args("com.a")), seed=False)
        self.assertFalse(any(p.is_file() for p in (self.device / "com.a").rglob("*")))
        self.assertEqual(
            sorted(p.name for p in (self.device / ".frostline-geo").iterdir()),
            ["GeoServices", "trustd"],
        )

    def test_a_standby_claim_takes_the_claimed_store_s_cache(self) -> None:
        geo_cache_dir = self.r["geo_cache_dir"]
        standby = argparse.Namespace(
            app_data_store=None, geo_cache_dir=None, dev_overlay_snapshot=None
        )
        self.assertIsNone(
            geo_cache_dir(standby)
        )  # a standby boots with no app, so with no cache
        self.assertEqual(
            geo_cache_dir(standby, self.device / "com.b"),
            self.device / "com.b" / appdata.GEO_CACHE,
        )
        self.assertIsNone(
            geo_cache_dir(
                argparse.Namespace(dev_overlay_snapshot="snap"), self.device / "com.b"
            )
        )
        os.environ["FROSTLINE_GEO_DEVICE_CACHE"] = "0"
        self.assertIsNone(geo_cache_dir(standby, self.device / "com.b"))


class OldDeviceCache(unittest.TestCase):
    """the device's old shared copy (appdata.OLD_DEVICE_CACHE) goes at the device's down and gc retention pass, and only as a
    real directory of this account"""

    def setUp(self) -> None:
        self.d = Path(scratch_dir(self.addCleanup))
        self.appdata = self.d / "appdata"
        import frostline_gc

        self.gc = frostline_gc

    def auto(self, live: frozenset = frozenset()) -> dict:
        """the retention pass `down` starts (_after_down -> auto_gc)"""
        return self.gc.auto(
            self.d,
            self.d / "runs",
            [self.d / "launch"],
            [],
            [],
            set(),
            env={},
            force=True,
            appdata_root=self.appdata,
            live_devices=live,
        )

    def test_the_down_and_gc_pass_retires_it_and_keeps_every_store(self) -> None:
        for device in ("d1", "d2", "@me@d3"):
            _put(self.appdata / device / ".frostline-geo/trustd/valid.sqlite3", b"old")
            _put(self.appdata / device / "com.a/geo-cache/trustd/valid.sqlite3", b"a")
        out = self.auto(live=frozenset({"d2"}))
        self.assertEqual(sorted(out.get("old_device_caches", [])), ["@me@d3", "d1"])
        for device in ("d1", "@me@d3"):
            self.assertFalse(os.path.lexists(self.appdata / device / ".frostline-geo"))
        self.assertTrue(
            (self.appdata / "d2/.frostline-geo").is_dir()
        )  # a live device's folder waits for its own down
        for device in ("d1", "d2", "@me@d3"):
            self.assertEqual(
                (
                    self.appdata / device / "com.a/geo-cache/trustd/valid.sqlite3"
                ).read_bytes(),
                b"a",
            )

    def test_a_link_at_the_old_cache_s_name_is_left_alone_and_not_followed(
        self,
    ) -> None:
        device = self.appdata / "d1"
        outside = self.d / "elsewhere"
        _put(outside / "keep", b"not the device's")
        device.mkdir(parents=True)
        (device / ".frostline-geo").symlink_to(outside)
        self.assertFalse(appdata.retire_device_cache(device))
        self.auto()
        self.assertEqual(os.readlink(device / ".frostline-geo"), str(outside))
        self.assertEqual((outside / "keep").read_bytes(), b"not the device's")

    def test_a_file_or_another_owner_s_folder_at_the_name_is_left_alone(self) -> None:
        device = self.appdata / "d1"
        _put(device / ".frostline-geo/trustd/valid.sqlite3", b"old")
        with mock.patch.object(appdata.os, "getuid", return_value=os.getuid() + 1):
            self.assertFalse(appdata.retire_device_cache(device))
        self.assertTrue((device / ".frostline-geo/trustd/valid.sqlite3").is_file())
        other = self.appdata / "d2"
        _put(other / ".frostline-geo", b"a file")
        self.assertFalse(appdata.retire_device_cache(other))
        self.assertEqual((other / ".frostline-geo").read_bytes(), b"a file")
        self.assertTrue(
            appdata.retire_device_cache(device)
        )  # this account's real folder goes
        self.assertFalse(os.path.lexists(device / ".frostline-geo"))


LAUNCH_PY = HERE.parents[1] / "runner/launch.py"
RUN_SH = HERE.parents[1] / "runner/run.sh"


def _launch(names: set[str]) -> dict:
    """launch.py's functions NAMES (and its RUN_NAME and RUNNER_LOCK), from its source"""
    tree = ast.parse(LAUNCH_PY.read_text())
    body: list[ast.stmt] = [
        n
        for n in tree.body
        if (isinstance(n, ast.FunctionDef) and n.name in names)
        or (
            isinstance(n, ast.Assign)
            and any(
                getattr(t, "id", "") in ("RUN_NAME", "RUNNER_LOCK") for t in n.targets
            )
        )
    ]
    import re

    ns = {
        "os": os,
        "re": re,
        "stat": stat,
        "Path": Path,
        "time": time,
        "secrets": secrets,
        "shutil": shutil,
    }
    exec(compile(ast.Module(body=body, type_ignores=[]), str(LAUNCH_PY), "exec"), ns)
    return ns


class WarmPhoneStore(unittest.TestCase):
    """launch.py --standby-store: what a warm phone starts with, and what its tree is shown for it"""

    def test_only_a_warm_phone_of_an_app_gets_the_flag(self) -> None:
        flags = _launch({"standby_store_flags"})["standby_store_flags"]
        env = {"FROSTLINE_STANDBY_STORE": "/s/appdata/d1/com.a"}
        named = ["--standby-store", "/s/appdata/d1/com.a"]
        self.assertEqual(flags(env, {"standby", "device"}, True), named)
        self.assertEqual(flags(env, {"device"}, True), [])
        self.assertEqual(flags(env, {"standby"}, False), [])
        self.assertEqual(flags({}, {"standby"}, True), [])
        self.assertEqual(
            flags({**env, "FROSTLINE_MAP_FILL": "1"}, {"standby"}, True), []
        )
        off = {**env, "FROSTLINE_STANDBY_HOME": "0"}
        self.assertEqual(flags(off, {"standby"}, True), [])


class Throwaway(unittest.TestCase):
    """a device launch without saved data: its own empty cache folder, never shared, gone when the launch ends"""

    def setUp(self) -> None:
        self.d = Path(scratch_dir(self.addCleanup))
        self.state = self.d / "state"
        self.state.mkdir()

    def test_two_launches_without_saved_data_on_one_device_never_share_a_cache_folder(
        self,
    ) -> None:
        ns = _launch(
            {
                "geo_cache_flags",
                "prepare_run",
                "private_dir",
                "make_time_page",
                "sweep_time_pages",
                "run_lock_free",
            }
        )
        env = {
            "FROSTLINE_DEVICE_DATA": str(self.state / "appdata/d1")
        }  # an ephemeral launch on d1: no store, no cache variable
        runs = [ns["prepare_run"](self.state) for _ in range(2)]
        dirs = [ns["geo_cache_flags"](self.state, run, False, env) for run in runs]
        self.assertEqual(
            dirs,
            [
                ["--geo-cache-dir", str(self.state / "control" / run / "geo-cache")]
                for run in runs
            ],
        )
        self.assertNotEqual(dirs[0], dirs[1])
        # a launch with saved data uses its store's folder, and a build device or an overlay none
        store = {"FROSTLINE_GEO_CACHE_DIR": "/s/appdata/d1/com.a/geo-cache", **env}
        self.assertEqual(
            ns["geo_cache_flags"](self.state, runs[0], True, store),
            ["--geo-cache-dir", "/s/appdata/d1/com.a/geo-cache"],
        )
        self.assertEqual(ns["geo_cache_flags"](self.state, runs[0], False, {}), [])

    def drop(
        self, ctl_name: str, unit: str = "ios-linux-app-h85-I-20261214T080000Z-abcdef"
    ) -> subprocess.CompletedProcess:
        """run.sh's drop_launch_geo_cache for this launch, as its teardown runs it"""
        src = RUN_SH.read_text()
        parts = []
        for name in ("fl_guest_read", "control_dir", "drop_launch_geo_cache"):
            start = src.index(f"\n{name}(){{") + 1
            end = (
                src.index("\n}\n", start) + 3
                if not src[start:].split("\n", 1)[0].endswith("}")
                else src.index("\n", start) + 1
            )
            parts.append(src[start:end])
        ctl = (
            self.state
            / "controller-runs"
            / ("app-h85-I-" + unit.removeprefix("ios-linux-app-h85-I-"))
        )
        ctl.mkdir(parents=True, exist_ok=True)
        (ctl / "app.stdout").write_text(str(self.state / "launch/r" / ctl_name) + "\n")
        script = "".join(parts) + "drop_launch_geo_cache\n"
        env = {
            "PATH": "/usr/bin:/bin",
            "R": str(self.state),
            "FROSTLINE_LAUNCH_UNIT": unit,
        }
        return subprocess.run(
            ["bash", "-c", "set -u\n" + script],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )

    def test_the_throwaway_is_gone_when_the_launch_ends(self) -> None:
        name = "20261214T080000Z-ab12"
        control = self.state / "control" / name
        _put(control / "geo-cache/trustd/valid.sqlite3", b"fetched in this launch")
        _put(control / "teardown", b"")
        res = self.drop(name)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertFalse(os.path.lexists(control / "geo-cache"))
        self.assertTrue(
            (control / "teardown").is_file()
        )  # nothing else in the control folder
        self.assertIn(
            "\n  drop_launch_geo_cache\n", RUN_SH.read_text()
        )  # the teardown (cleanup_launch_storage) runs it

    def test_a_link_at_the_throwaway_s_name_is_not_followed(self) -> None:
        name = "20261214T080000Z-ab13"
        control = self.state / "control" / name
        control.mkdir(parents=True)
        _put(self.d / "elsewhere/keep", b"keep")
        (control / "geo-cache").symlink_to(self.d / "elsewhere")
        res = self.drop(name)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual((self.d / "elsewhere/keep").read_bytes(), b"keep")

    def test_a_standby_starts_empty_and_its_claim_takes_the_store_s_cache_and_drops_the_throwaway(
        self,
    ) -> None:
        r = _runner(GEO)
        control = self.state / "control/20261214T080000Z-ab14"
        throwaway = control / "geo-cache"
        throwaway.mkdir(parents=True)  # launch.py names it; empty
        store = self.state / "appdata/d1/com.a"
        _put(store / "geo-cache/trustd/valid.sqlite3", b"a")
        args = argparse.Namespace(
            app_data_store=None, geo_cache_dir=throwaway, dev_overlay_snapshot=None
        )
        users = self.d / "p/Users/runner"
        users.mkdir(parents=True)
        boot = r["geo_cache_dir"](args)
        self.assertEqual(boot, throwaway)
        self.assertEqual(
            set(r["geo_caches"](users, boot).values()), {"none"}
        )  # starts empty
        self.assertEqual(_home_files(users), {})
        _put(
            throwaway / "geod/x", b"standby"
        )  # whatever the standby kept before its claim
        claimed = r["claim_geo_cache"](args, store, boot, control)
        self.assertEqual(claimed, store / "geo-cache")
        self.assertFalse(os.path.lexists(throwaway))
        r["geo_caches"](users, claimed)
        self.assertEqual(
            _home_files(users), {"private/var/protected/trustd/valid.sqlite3": b"a"}
        )
        # a claim keeps a cache that is not the throwaway (only CONTROL/geo-cache is ever removed)
        other = self.d / "not-control"
        other.mkdir()
        self.assertEqual(
            r["claim_geo_cache"](args, store, store / "geo-cache", other),
            store / "geo-cache",
        )
        self.assertTrue((store / "geo-cache/trustd/valid.sqlite3").is_file())
        # nor a current folder outside CONTROL (another store's cache, say), even one named geo-cache
        elsewhere = self.state / "appdata/d1/com.b/geo-cache"
        _put(elsewhere / "trustd/valid.sqlite3", b"b")
        self.assertEqual(
            r["claim_geo_cache"](args, store, elsewhere, control), store / "geo-cache"
        )
        self.assertEqual((elsewhere / "trustd/valid.sqlite3").read_bytes(), b"b")


class StoreSize(unittest.TestCase):
    """a save records the store's size with the app's own caches in it: the saved-data lists and the room refusals read it"""

    def setUp(self) -> None:
        self.d = Path(scratch_dir(self.addCleanup))

    def saved_bytes(self, store: Path) -> int:
        home = self.d / "home"
        home.mkdir(exist_ok=True)
        (home / "Documents").mkdir(exist_ok=True)
        (home / "Documents/note.txt").write_bytes(b"n" * 100)
        fd = os.open(home, os.O_RDONLY | os.O_DIRECTORY)
        try:
            appdata._save_home(fd, store, time.monotonic())
        finally:
            os.close(fd)
        return int(json.loads((store / "meta.json").read_text())["bytes"])

    def test_the_app_s_cache_counts_in_its_store_size(self) -> None:
        plain = self.saved_bytes(self.d / "appdata/d1/com.a")
        store = self.d / "appdata/d1/com.b"
        _put(store / "geo-cache/trustd/valid.sqlite3", b"v" * 10000)
        _put(
            self.d / "appdata/d1/.frostline-geo/trustd/valid.sqlite3", b"o" * 50000
        )  # not the app's: not counted
        self.assertEqual(
            self.saved_bytes(store) - plain, 10000 + 2 * 4096
        )  # the file and the trustd folder, as a save counts

    def test_a_link_at_the_cache_s_name_counts_nothing(self) -> None:
        big = self.d / "elsewhere"
        _put(big / "trustd/valid.sqlite3", b"x" * 50000)
        store = self.d / "appdata/d1/com.c"
        store.mkdir(parents=True)
        (store / "geo-cache").symlink_to(big)
        self.assertEqual(appdata.cache_bytes(store), 0)


class ShownPrepare(unittest.TestCase):
    """appdata.prepare_shown makes what a device's tree is shown on the host, as this user's own, never through a link"""

    def setUp(self) -> None:
        self.root = Path(scratch_dir(self.addCleanup)) / "appdata"
        self.root.mkdir()

    def test_a_folder_of_another_owner_is_refused(self) -> None:
        (self.root / "d1/com.a").mkdir(parents=True)
        with mock.patch.object(appdata.os, "getuid", return_value=os.getuid() + 1):
            for name in ("d1/com.a", "d1/.com.a.lock"):
                with self.subTest(name=name), self.assertRaises(ValueError):
                    appdata.prepare_shown(self.root, name)

    def test_a_link_at_the_lock_s_name_is_never_opened_through(self) -> None:
        (self.root / "d1").mkdir()
        target = self.root.parent / "made-through-the-link"
        (self.root / "d1/.com.a.lock").symlink_to(target)
        with self.assertRaises((OSError, ValueError)):
            appdata.prepare_shown(self.root, "d1/.com.a.lock")
        self.assertFalse(os.path.lexists(target))


class RelaunchAnotherApp(unittest.TestCase):
    """relaunch --app with another app's build is refused on the host before it is staged, so the runner never starts a
    generation of B on A's store: B never reads A's map and trust caches, and never writes into them"""

    def test_a_build_of_another_app_never_reaches_the_cache_handoff(self) -> None:
        import plistlib

        from test_relaunch_app_differs import Fail, _load

        d = Path(scratch_dir(self.addCleanup))
        store = d / "appdata/d1/com.example.first"
        _put(store / "geo-cache/trustd/valid.sqlite3", b"a")
        _put(store / "geo-cache/geod/tile", b"t")
        before = _home_files(store)
        app = d / "Second; touch x/Second.app"
        app.mkdir(parents=True)
        (app / "Info.plist").write_bytes(
            plistlib.dumps({"CFBundleIdentifier": "com.example.second"})
        )
        calls: list[tuple[str, object]] = []
        session = {
            "variant": "device",
            "app": {"bundle_id": "com.example.first"},
            "app_data": {"store": str(store)},
        }
        with self.assertRaises(Fail) as caught:
            _load(calls)["_relaunch_stage_locked"](
                session, argparse.Namespace(app=str(app))
            )
        self.assertEqual(caught.exception.kind, "app-differs")
        self.assertEqual(
            calls, []
        )  # nothing staged, no receipt for the runner, nothing shown to the tree
        self.assertEqual(_home_files(store), before)


if __name__ == "__main__":
    unittest.main()
