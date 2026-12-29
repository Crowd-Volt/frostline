"""The saved app data of ended agent sessions and proofs (frostline_gc.reclaim_session_data / auto / held_records).

Canary r12 (11-30): lab 2's STATE/appdata held 632 folders of @rowan@a-ID (31 GiB, each a session's Settings and Safari data),
more than the account's 20 GiB archive share, so the Go `test` verb refused every call with "no room: account for appdata" and the
build stage went red. A session's device is never named again, so what it saved is reclaimed once no live session holds it and
nothing has written it for the age bound.
Run: python3 -m unittest canon/stack/tools/tests/test_gc_session_data.py"""

import json
import os
import sys
import tempfile
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True
import frostline_gc as GC  # noqa: E402
import frostline_names as NAMES  # noqa: E402
import frostline_session as SS  # noqa: E402

BUNDLE = "com.apple.Preferences"


class SessionData(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.appdata = self.root / "appdata"
        self.appdata.mkdir()
        self.now = time.time()

    def store(
        self, key: str, age_h: float, bundles: tuple[str, ...] = (BUNDLE,)
    ) -> Path:
        """a saved-data key folder whose newest write is AGE_H hours old"""
        d = self.appdata / key
        d.mkdir()
        t = self.now - age_h * 3600
        for b in bundles:
            (d / b / "home").mkdir(parents=True)
            (d / b / "home" / "prefs.plist").write_bytes(b"x" * 100)
            (d / b / "meta.json").write_text("{}")
            (d / f".{b}.lock").write_text("")
            for p in (
                d / b / "home" / "prefs.plist",
                d / b / "home",
                d / b / "meta.json",
                d / b,
                d / f".{b}.lock",
            ):
                os.utime(p, (t, t))
        os.utime(d, (t, t))
        return d

    def auto(
        self,
        live: frozenset = frozenset(),
        env: dict | None = None,
        budget_s: float = 20.0,
        clock: Callable[[], float] = time.time,
        pins: frozenset = frozenset(),
    ) -> dict:
        return GC.auto(
            self.root,
            self.root / "runs",
            [self.root / "launch"],
            [],
            [],
            set(pins),
            env=env or {},
            now=self.now,
            force=True,
            budget_s=budget_s,
            clock=clock,
            appdata_root=self.appdata,
            live_devices=live,
        )

    def test_the_prefix_is_the_sessions_device_prefix(self) -> None:
        self.assertEqual(GC.SESSION_DEVICE_PREFIX, SS.DEVICE_PREFIX)

    def test_an_old_session_devices_store_goes_with_its_lock_files(self) -> None:
        old = self.store(
            "@rowan@a-fc0168311903", 30, bundles=(BUNDLE, "com.apple.mobilesafari")
        )
        out = self.auto()
        self.assertFalse(old.exists())
        self.assertEqual(out["session_data"]["removed"], ["@rowan@a-fc0168311903"])
        self.assertEqual(
            os.listdir(self.appdata), [], "no .lock or .rm file is left behind"
        )

    def test_solo_keys_are_matched_too(self) -> None:
        old = self.store("a-abc123", 48)
        self.auto()
        self.assertFalse(old.exists())

    def test_what_a_session_saved_under_another_ios_is_the_sessions_too(self) -> None:
        self.assertEqual(GC.OTHER_IOS, NAMES.OTHER_IOS)
        self.assertTrue(GC.is_proof("proof-0123456789.ios-27.2"))
        old, held = (
            self.store("a-abc123.ios-27.2", 48),
            self.store("a-def456.ios-27.2", 48),
        )
        self.auto(live=frozenset({"a-def456"}))
        self.assertFalse(old.exists())
        self.assertTrue(held.exists())  # its device runs

    def test_what_is_not_a_session_device_is_never_touched(self) -> None:
        keep = [
            self.store("@rowan", 500),  # the account's own default device
            self.store(
                "@rowan@proof-mine", 500
            ),  # a person's device that only starts like a proof's
            self.store("proof-03164ea31c-2", 500),
            self.store("@frostline-board@frostline-boar-2", 500),
            self.store("default", 500),
            self.store("@rowan@banana", 500),  # contains "a" but not a-ID
            self.store(
                "@a-team@rowan-2", 500
            ),  # an account named a-team: the device is rowan-2
        ]
        out = self.auto()
        self.assertTrue(all(p.exists() for p in keep))
        self.assertNotIn("session_data", out)

    def test_a_finished_proof_devices_store_goes_and_a_live_ones_stays(self) -> None:
        solo = self.store("proof-0123456789", 30)
        member = self.store("@rowan@proof-03164ea31c", 30)
        live = self.store("@rowan@proof-abcdefabcd", 30)
        young = self.store("proof-9999999999", 1)
        self.auto(live=frozenset({"proof-abcdefabcd"}))
        self.assertFalse(solo.exists() or member.exists())
        self.assertTrue(live.exists() and young.exists())

    def session(self, rel: str, text: str) -> None:
        path = self.root / "sessions" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def test_an_open_sessions_device_keeps_its_data_however_long_it_is_down(
        self,
    ) -> None:
        mine = self.store("a-mine", 500)
        scoped = self.store("@rowan@a-scoped", 500)
        torn = self.store("a-torn", 500)
        slot = self.store("a-recorded", 500)
        over = self.store("a-over", 500)
        self.session("mine.json", '{"id":"mine","device":"a-mine"}')
        self.session("scopes/tok/scoped.json", '{"id":"scoped"}')
        self.session("torn.json", "{")
        self.session("other.json", '{"id":"other","device":"a-recorded"}')
        self.session(".over.123.tmp", "{}")
        self.session("over.keeper.lock", "")
        self.auto()
        self.assertTrue(all(p.exists() for p in (mine, scoped, torn, slot)))
        self.assertFalse(over.exists())

    def test_a_sessions_folder_that_cannot_be_listed_removes_no_data(self) -> None:
        old = self.store("a-abc123", 48)
        (self.root / "sessions").write_text("not a folder")
        out = self.auto()
        self.assertTrue(old.exists())
        self.assertIn("NotADirectoryError", out["error"])

    def test_a_pinned_store_stays(self) -> None:
        marked = self.store("proof-1111111111", 30)
        (marked / "KEEP").write_text("")
        old = self.now - 30 * 3600
        os.utime(marked, (old, old))
        by_key = self.store("@rowan@proof-2222222222", 30)
        by_device = self.store("@rowan@a-kept", 30)
        other = self.store("proof-3333333333", 30)
        self.auto(pins=frozenset({"@rowan@proof-2222222222", "a-kept"}))
        self.assertTrue(marked.exists() and by_key.exists() and by_device.exists())
        self.assertFalse(other.exists())

    def test_only_a_finished_proof_devices_last_record_is_not_held(self) -> None:
        def session(state: str, name: str) -> dict:
            return {"state": state, "run": f"/r/{name}", "app_run": f"/l/{name}"}

        held = GC.held_records(
            {
                "proof-0123456789": session("ended", "done"),
                "@rowan@proof-03164ea31c": session("failed", "failed"),
                "proof-abcdefabcd": session("ready", "live"),
                "a-abc123": session("ended", "agent"),
                "rowan-2": session("ended", "mine"),
                "@solo": session("ended", "solo"),
            }
        )
        self.assertEqual(
            sorted(held),
            sorted(
                f"/{d}/{n}" for d in "rl" for n in ("live", "agent", "mine", "solo")
            ),
        )

    def test_a_young_store_a_live_session_and_a_recently_written_one_stay(self) -> None:
        young = self.store("@rowan@a-young", 1)
        live = self.store("@rowan@a-live", 300)
        busy = self.store("@rowan@a-busy", 300)
        t = self.now - 600  # a periodic save wrote a file ten minutes ago
        os.utime(busy / BUNDLE / "meta.json", (t, t))
        self.auto(live=frozenset({"a-live"}))
        self.assertTrue(young.exists() and live.exists() and busy.exists())

    def test_the_idle_bound_is_three_hours_whatever_the_records_bound_says(
        self,
    ) -> None:
        young = self.store("@rowan@a-young", 2.5)
        old = self.store("@rowan@a-old", 3.5)
        self.auto(env={"FROSTLINE_RUNS_MAX_AGE_H": "48"})
        self.assertTrue(young.exists())
        self.assertFalse(old.exists())

    def test_a_link_in_a_stores_place_is_not_followed(self) -> None:
        target = self.root / "elsewhere"
        target.mkdir()
        (target / "keep").write_text("x")
        os.symlink(target, self.appdata / "@rowan@a-link")
        self.auto()
        self.assertTrue((target / "keep").exists())

    def test_the_oldest_go_first_and_a_pass_out_of_time_leaves_the_rest(self) -> None:
        for i in range(6):
            self.store(f"@rowan@a-s{i}", 100 + i)
        ticks = iter(range(1000))
        out = self.auto(budget_s=1.0, clock=lambda: next(ticks) * 10.0)
        self.assertEqual(out["session_data"]["removed_count"], GC.WORK_MIN_ATTEMPTS)
        self.assertEqual(out["deferred_count"], 3)
        self.assertEqual(
            sorted(os.listdir(self.appdata)),
            ["@rowan@a-s0", "@rowan@a-s1", "@rowan@a-s2"],
        )
        self.assertTrue(
            json.loads((self.root / GC.AUTO_STAMP).read_text())["more"],
            "another pass is asked for soon",
        )

    def test_a_store_that_will_not_go_is_reported_and_the_rest_still_go(self) -> None:
        bad = self.store("@rowan@a-bad", 200)
        good = self.store("@rowan@a-good", 100)
        import appdata

        real = appdata.remove_store

        def fail_bad(path: Path) -> None:
            if "a-bad" in str(path):
                raise PermissionError("busy")
            return real(path)

        with mock.patch.object(appdata, "remove_store", fail_bad):
            out = self.auto()
        self.assertTrue(bad.exists())
        self.assertFalse(good.exists())
        self.assertEqual(out["session_data"]["refused_count"], 1)
        self.assertNotIn("error", out)


if __name__ == "__main__":
    unittest.main()
