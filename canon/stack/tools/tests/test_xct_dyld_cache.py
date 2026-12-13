"""xct-dyld-cache: the XCUITest view's shared cache on the kit record, in status / `wait --for cache-ready`, and the lazy build.

On a tenancy-store box the XCUITest view's generation could never be carried (EXDEV across the store's bind; the runtime fix and
its test are test_dyld_cache_cross_mount.py) and no background build makes it, while `cache-ready` passed on the plain view's
admitted key (MEASURED lab 3 and lab 5, sealed 4.38.32). Offline: fake kits and records, no cache bytes."""

import hashlib
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from _scratch import run_folder_tmp
from test_wait import F

run_folder_tmp()  # fixtures in a device run folder: its guest files are opened beneath it

STACK = Path(__file__).resolve().parents[2]
SRC = next(
    (
        p
        for p in (
            STACK.parent / "frostline/runtime/ui-runtime-inputs/dyld_cache.py",
            STACK.parents[1] / "runtime/ui-runtime-inputs/dyld_cache.py",
        )
        if p.is_file()
    ),
    None,
)
if SRC is None:
    raise unittest.SkipTest("dyld_cache.py not found next to this stack")
spec = importlib.util.spec_from_file_location("dyld_cache_xct", SRC)
assert spec is not None and spec.loader is not None
DC = importlib.util.module_from_spec(spec)
spec.loader.exec_module(DC)

PLAIN, XCT, OLD = "a" * 64, "b" * 64, "c" * 64


class KitRecord(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "state/protected/dyld"
        self.root.mkdir(parents=True)
        self.home = self.base / "kit"
        self.home.mkdir()
        (self.home / "KIT-MANIFEST.sha256").write_text("manifest\n")
        self.kid = DC.kit_id(self.home)

    def entry(self) -> dict:
        return json.loads((self.root / DC.KITS_FILE).read_text())[self.kid]

    def test_an_xct_admission_is_kept_but_key_stays_the_plain_views(self) -> None:
        DC.note_kit(self.root, PLAIN, self.home, view="app")
        DC.note_kit(self.root, XCT, self.home, view="xct")
        e = self.entry()
        self.assertEqual(
            e["key"], PLAIN
        )  # status, cache-ready and the boot readahead read `key`
        self.assertEqual(e["keys"], [XCT, PLAIN])  # prune and the store keep both
        DC.note_kit(self.root, PLAIN, self.home, view="app")
        self.assertEqual(
            self.entry()["keys"], [PLAIN, XCT]
        )  # a repeat admission writes nothing

    def test_a_first_xct_admission_does_not_make_a_plain_key(self) -> None:
        DC.note_kit(self.root, XCT, self.home, view="xct")
        self.assertNotIn("key", self.entry())

    def test_a_miss_is_kept_until_that_view_admits(self) -> None:
        DC.note_kit(self.root, PLAIN, self.home, view="app")
        DC.note_miss(
            self.root, "xct", XCT, "OSError(18, 'Invalid cross-device link')", self.home
        )
        self.assertEqual(self.entry()["misses"]["xct"]["key"], XCT)
        self.assertEqual(
            self.entry()["misses"]["xct"]["plain"], PLAIN
        )  # readers drop it once the plain key changes
        DC.note_kit(
            self.root, OLD, self.home, view="app"
        )  # another view's admission says nothing of it
        self.assertIn("xct", self.entry()["misses"])
        DC.note_kit(self.root, XCT, self.home, view="xct")
        self.assertNotIn("misses", self.entry())
        self.assertEqual(self.entry()["key"], OLD)

    def test_the_writers_never_fail_a_launch(self) -> None:
        self.assertIsNone(
            DC.note_miss(self.base / "missing", "xct", XCT, "x", self.home)
        )
        self.assertIsNone(
            DC.note_kit(self.root, PLAIN, self.base / "not-a-kit", view="xct")
        )


class Readiness(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = root = Path(tmp.name)
        self.home = root / "kit"
        self.home.mkdir()
        (self.home / "KIT-MANIFEST.sha256").write_text("manifest\n")
        (root / "protected/dyld").mkdir(parents=True)
        (root / "machine.json").write_text("{}")
        os.utime(root / "machine.json", (0, 0))  # derived before every miss below
        patches = mock.patch.multiple(
            F,
            R=root,
            AGENT_ROOT=root,
            BG_RECORD=root / "bgcache.json",
            BG_WANT=root / "bgcache.want",
            BG_STARTING=root / "bgcache.starting",
            BG_HOLDER=root / "bgcache.holder",
            BG_LOCK=root / "bgcache.lock",
            INSTALLED=True,
            DEVICE=None,
            read_session=lambda: None,
            stored_sessions=lambda *_: {},
            CFG=SimpleNamespace(home=self.home, protected=root / "protected"),
        )
        patches.start()
        self.addCleanup(patches.stop)
        F._bg_write(
            {
                "kit": str(self.home),
                "state": "done",
                "result": {"dyld_cache": {"state": "admitted", "key": PLAIN}},
            }
        )

    def record(self, entry: dict, kid: str | None = None) -> None:
        kid = kid or "manifest:" + hashlib.sha256(b"manifest\n").hexdigest()
        (self.root / "protected/dyld/kit-generations.json").write_text(
            json.dumps({kid: entry})
        )

    def test_cache_ready_is_false_while_xct_launches_are_refused_the_cache(
        self,
    ) -> None:
        self.record(
            {
                "key": PLAIN,
                "misses": {
                    "xct": {
                        "key": XCT,
                        "reason": "OSError(18, 'Invalid cross-device link')",
                        "plain": PLAIN,
                        "at": 1,
                    }
                },
            }
        )
        with mock.patch.object(F, "_admitted_shared_cache", return_value=PLAIN):
            sc = F._shared_cache_state()
            self.assertFalse(F._cache_ready(sc))
            self.assertTrue(sc["uncached"])
            self.assertIn("XCUITest", sc["note"])
            self.assertIn("cross-device", sc["note"])
            self.assertEqual(sc["admitted_key"], PLAIN)
            warning = F._cache_launch_warning("", xct=True, ui_test=True) or ""
            self.assertIn("last XCUITest launch was refused", warning)
            self.assertIsNone(F._cache_launch_warning(""))  # a plain launch is cached

    def test_a_miss_goes_stale_when_the_plain_key_changes_or_the_box_is_rederived(
        self,
    ) -> None:
        miss = {"key": XCT, "reason": "r", "at": 10, "plain": OLD}
        self.record({"key": PLAIN, "misses": {"xct": miss}})
        with mock.patch.object(F, "_admitted_shared_cache", return_value=PLAIN):
            self.assertTrue(F._cache_ready(F._shared_cache_state()))
            self.record({"key": PLAIN, "misses": {"xct": dict(miss, plain=PLAIN)}})
            self.assertFalse(F._cache_ready(F._shared_cache_state()))
            os.utime(
                self.root / "machine.json", (20, 20)
            )  # install.sh re-derived since
            self.assertTrue(F._cache_ready(F._shared_cache_state()))

    def test_cache_ready_without_a_miss_or_with_another_kits(self) -> None:
        self.record({"key": PLAIN})
        with mock.patch.object(F, "_admitted_shared_cache", return_value=PLAIN):
            self.assertTrue(F._cache_ready(F._shared_cache_state()))
        self.record(
            {"key": PLAIN, "misses": {"xct": {"key": XCT, "reason": "r", "at": 1}}},
            kid="manifest:" + "d" * 64,
        )
        with mock.patch.object(F, "_admitted_shared_cache", return_value=PLAIN):
            self.assertTrue(F._cache_ready(F._shared_cache_state()))


class LazyBuild(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "result.json").write_text(
            json.dumps(
                {
                    "dyld_cache": {
                        "state": "not-admitted",
                        "key": XCT,
                        "reason": "CacheAbsent",
                    }
                }
            )
        )
        app = root / "Settings.app"
        app.mkdir()
        patches = mock.patch.multiple(
            F,
            AGENT_ROOT=root,
            BG_RECORD=root / "bgcache.json",
            BG_LOCK=root / "bgcache.lock",
            BG_HOLDER=root / "bgcache.holder",
            INSTALLED=True,
            own_app_run=lambda s: root,
            _runtime_settings_app=lambda: app,
        )
        patches.start()
        self.addCleanup(patches.stop)

    def test_an_xct_miss_starts_no_plain_build_once_the_plain_view_is_admitted(
        self,
    ) -> None:
        with (
            mock.patch.object(F, "_admitted_shared_cache", return_value=PLAIN),
            mock.patch.object(F, "_cache_spawn") as spawn,
        ):
            out = F._cache_lazy({"xct": "/x/config.json", "variant": ""}, None)
        spawn.assert_not_called()  # it would admit the plain key at once and hold the cache lock (the next launch: CacheBusy)
        self.assertEqual((out or {}).get("view"), "xct")
        with (
            mock.patch.object(F, "_admitted_shared_cache", return_value=None),
            mock.patch.object(
                F, "_cache_spawn", return_value={"state": "building"}
            ) as spawn,
        ):
            F._cache_lazy(
                {"xct": "/x/config.json", "variant": ""}, None
            )  # no plain generation: its build makes the donor
        spawn.assert_called_once()


if __name__ == "__main__":
    unittest.main()
