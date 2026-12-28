"""A warm phone starts with what its own app saved (run.py standby_home_start), so a claim of that app copies nothing and stops no service.
The home is taken as it is only while the app's saved data is what it was, for the same app, on the same device, and not to clear it; in
every other case the claim puts in the home that it would have made before, and nothing of the first one stays. Host-only; the claim runs
through the runner's own _generations, with the driver of test_standby_claim_before_prestart."""

import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_standby_claim_before_prestart as driver  # noqa: E402

runner: Any = driver.runner
BID = "org.example.app"


def tree(folder: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(folder)): p.read_bytes()
        for p in sorted(folder.rglob("*"))
        if p.is_file()
    }


def saved(state: Path, bundle_id: str, text: bytes = b"saved") -> Path:
    """the saved data of an app on the device `phone`, long enough ago"""
    store = state / "appdata/phone" / bundle_id
    (store / "home/Library/Preferences").mkdir(parents=True)
    (store / "home/Library/Preferences/note.plist").write_bytes(text)
    (store / "home/Documents").mkdir()
    (store / "home/Documents/a.txt").write_bytes(text)
    (store / "geo-cache/trustd").mkdir(parents=True)
    (store / "geo-cache/trustd/valid.sqlite3").write_bytes(b"list")
    os.utime(store / "geo-cache/trustd/valid.sqlite3", (1e9, 1e9))
    return store


def settle() -> None:
    time.sleep(runner.STORE_TICK_NS / 1e9 + 0.02)


class StoreState(unittest.TestCase):
    def setUp(self) -> None:
        self.store = saved(Path(self.enterContext(tempfile.TemporaryDirectory())), BID)
        settle()

    def test_the_same_data_reads_the_same(self) -> None:
        first = runner.store_state(self.store)
        self.assertIsInstance(first, str)
        for p in self.store.rglob("*"):
            if p.is_file():
                p.read_bytes()
        (self.store / "lock").touch()  # nothing that a start takes
        self.assertEqual(runner.store_state(self.store), first)

    def test_every_change_is_seen(self) -> None:
        note = self.store / "home/Library/Preferences/note.plist"

        def rewritten_with_the_old_time() -> None:
            st = note.stat()
            note.write_bytes(b"SAVED")
            os.utime(note, ns=(st.st_atime_ns, st.st_mtime_ns))

        def replaced_by_the_same_bytes() -> None:
            shutil.copy2(note, note.with_name("new"))
            os.replace(note.with_name("new"), note)

        def the_whole_home_saved_again() -> None:
            shutil.copytree(self.store / "home", self.store / "new", symlinks=True)
            (self.store / "home").rename(self.store / "home.old")
            (self.store / "new").rename(self.store / "home")
            shutil.rmtree(self.store / "home.old")

        changes = (
            rewritten_with_the_old_time,
            replaced_by_the_same_bytes,
            the_whole_home_saved_again,
            lambda: note.chmod(0o600),
            lambda: (self.store / "home/Documents/b.txt").touch(),
            lambda: (self.store / "home/Documents/a.txt").unlink(),
            lambda: (self.store / "geo-cache/trustd/valid.sqlite3").write_bytes(b"new"),
            lambda: shutil.rmtree(self.store / "home"),
        )
        for i, change in enumerate(changes):
            with self.subTest(i=i, change=change.__name__):
                before = runner.store_state(self.store)
                self.assertIsNotNone(before)
                change()
                settle()
                self.assertNotEqual(runner.store_state(self.store), before)

    def test_what_changed_just_now_cannot_be_told(self) -> None:
        (self.store / "home/Documents/a.txt").write_bytes(b"x")
        self.assertIsNone(runner.store_state(self.store))


class Claim(unittest.TestCase):
    """the claims of a warm phone that started with the home of BID"""

    def setUp(self) -> None:
        self.d = driver.ClaimBeforePrestart("run_runner")
        self.d.setUp()
        self.addCleanup(self.d.doCleanups)
        self.root: Path = self.d.root
        self.output = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = saved(self.output, BID)
        settle()
        self.users, self.empty = self.root / "users", self.root / "seed"
        for home in (self.users, self.empty):
            (home / "seeded.plist").write_bytes(b"seed")
        self.args = SimpleNamespace(
            standby_store=self.store, map_store=None, geo_cache_dir=None
        )
        self.record: dict[str, Any] = {}
        self.stopped, self.lsd_goes_in = 0, True

    def start(self) -> dict[str, Any] | None:
        return runner.standby_home_start(
            self.args,
            self.record,
            BID,
            self.root,
            self.users,
            self.empty,
            {"seeded.plist"},
        )

    def claim(
        self, home: dict[str, Any] | None, bundle_id: str = BID, **body: Any
    ) -> dict[str, Any]:  # noqa: ANN401
        """the claim's record; what the app then finds is in self.users"""
        store = self.output / "appdata/phone" / bundle_id
        said = {
            "t": time.time(),
            "app": "/claimed.app",
            "app_data_store": str(store),
            **body,
        }

        def ask() -> None:
            tmp = self.d.control / ".frostline-claim.req.tmp"
            tmp.write_text(json.dumps(said))
            tmp.rename(self.d.control / runner.STANDBY_CLAIM)

        def exchange(
            users: Path,
            staged: Path | None,
            *a: Any,
            **_k: object,  # noqa: ANN401
        ) -> tuple[dict, float, bool]:
            self.stopped += 1
            pairs = a[6]
            for tmp, live in pairs or () if self.lsd_goes_in else ():
                tmp.rename(live)
            if staged is not None:
                aside = users.with_name("aside")
                users.rename(aside)
                staged.rename(users)
                aside.rename(staged)
            return {}, 0.0, bool(pairs) and self.lsd_goes_in

        state = self.d.state

        def with_home() -> dict[str, Any]:
            s = state()
            s["standby_home"], s["users_seed"], s["geo_dir"] = (
                home,
                [("seeded.plist", b"seed")],
                None,
            )
            s["standby_seed_id"] = None
            s["record"].update(self.record)
            s["workspace"] = SimpleNamespace(output_root=lambda: self.output)
            vars(s["args"]).update(map_store=None, map_fill=False, icon_sets=None)
            (self.root / "stderr.log").touch()
            return s

        self.d.claimed = {"bundle_id": bundle_id, "executable": "Claim"}
        with (
            mock.patch.object(self.d, "state", with_home),
            mock.patch.object(runner, "standby_exchange_home", exchange),
            mock.patch.object(runner, "icons_start"),
        ):
            return self.d.run_runner(on_settled=ask)

    def test_its_own_app_finds_the_home_that_was_there_since_the_start(self) -> None:
        home = self.start()
        assert home is not None
        self.assertEqual(self.record["standby_home"]["home"], "saved")
        (self.users / "Library/made-by-a-service").write_bytes(b"kept")
        sb = self.claim(home)
        self.assertEqual(self.stopped, 0)
        self.assertEqual(sb["home"], "since the start")
        found = tree(self.users)
        self.assertEqual(found["Documents/a.txt"], b"saved")
        self.assertEqual(found["Library/made-by-a-service"], b"kept")
        self.assertEqual(found["seeded.plist"], b"seed")
        self.assertEqual(sb["geo_cache"]["trustd"], 1)
        self.assertEqual(found["private/var/protected/trustd/valid.sqlite3"], b"list")
        self.assertFalse(self.empty.exists())
        told = json.loads((self.root / ".frostline-appdata.json").read_text())
        self.assertEqual(
            (told["store"], told["restore"]), (str(self.store), "restored")
        )
        named = json.loads((self.d.control / runner.STANDBY_APPDATA).read_text())
        self.assertEqual(named, {"store": str(self.store), "bundle_id": BID})

    def test_any_other_claim_finds_nothing_of_it(self) -> None:
        other = saved(self.output, "org.example.other", b"other")

        def saved_again() -> None:
            (self.store / "home/Documents/a.txt").write_bytes(b"newer")

        cases: dict[str, tuple[Any, dict[str, Any], bytes | None]] = {
            "another app": (None, {"bundle_id": "org.example.other"}, b"other"),
            "an app that saved nothing": (None, {"bundle_id": "org.example.new"}, None),
            "its app, its data cleared": (
                lambda: shutil.rmtree(self.store / "home"),
                {"clear_state": True},
                None,
            ),
            "its app, to clear it": (None, {"clear_state": True}, b"saved"),
            "its app, without its data": (None, {"app_data_store": None}, None),
            "its app, its data changed since": (saved_again, {}, b"newer"),
        }
        self.assertTrue(other.is_dir())
        for name, (change, body, text) in cases.items():
            with self.subTest(name):
                self.doCleanups()
                self.setUp()
                saved(self.output, "org.example.other", b"other")
                home = self.start()
                self.assertIsNotNone(home)
                (self.users / "Library/made-by-a-service").write_bytes(b"gone")
                if change:
                    change()
                    settle()
                sb = self.claim(home, **body)
                self.assertEqual(self.stopped, 1)
                self.assertNotIn("home", sb)
                found = tree(self.users)
                self.assertEqual(found.get("Documents/a.txt"), text)
                self.assertNotIn("Library/made-by-a-service", found)
                self.assertEqual(found["seeded.plist"], b"seed")
                self.assertFalse(self.empty.exists())

    def lsd(self) -> tuple[Path, Path, Path]:
        """(the phone's folder of registrations, the app's kept ones, the system's alone): the phone started with the app's"""
        inside = self.root / "shared-resources/var/db/lsd"
        kept, system = self.output / "lsd/app-1", self.output / "lsd/system"
        live = inside / "x-v2.csstore"  # the user's name: a phone has no other
        for file, text in (
            (live, b"app"),
            (kept / "System-x-v2.csstore", b"app"),
            (system / "System-x-v2.csstore", b"system"),
        ):
            file.parent.mkdir(parents=True)
            file.write_bytes(text)
        files = runner.lsd_store_files(kept)
        self.record["standby_lsd"] = {
            "state": runner.files_state(files),
            "system": str(system),
        }
        return live, kept, system

    def test_a_registration_that_was_there_since_the_start_stays(self) -> None:
        inside, kept, _system = self.lsd()
        self.d.lsd_kept = runner.lsd_store_files(kept)
        self.claim(self.start())
        self.assertEqual((self.stopped, inside.read_bytes()), (0, b"app"))
        self.assertEqual(self.d.registered, {"claimed"})

    def test_a_registration_kept_anew_since_goes_in(self) -> None:
        inside, kept, _system = self.lsd()
        (kept / "System-x-v2.csstore").write_bytes(b"newer")
        self.d.lsd_kept = runner.lsd_store_files(kept)
        self.claim(self.start())
        self.assertEqual((self.stopped, inside.read_bytes()), (1, b"newer"))
        self.assertEqual(self.d.registered, {"claimed"})
        self.d.lsd_keep.assert_not_called()

    def test_an_app_without_a_kept_registration_gets_the_systems_and_registers(
        self,
    ) -> None:
        inside, _kept, _system = self.lsd()
        self.claim(self.start())
        self.assertEqual((self.stopped, inside.read_bytes()), (1, b"system"))
        self.assertEqual(self.d.registered, set())
        self.d.lsd_keep.assert_called_once()  # its next start needs none

    def test_a_registration_on_top_of_another_apps_is_not_kept(self) -> None:
        self.lsd()
        self.lsd_goes_in = False  # its service runs and cannot be started again
        self.claim(self.start())
        self.d.lsd_keep.assert_not_called()

    def test_a_home_that_cannot_be_restored_leaves_the_empty_one(self) -> None:
        def half(users: Path, *_a: object, **_k: object) -> dict[str, Any]:
            (users / "half").write_bytes(b"x")
            return {"restore": "skipped", "why": "no room"}

        with mock.patch.object(runner, "app_data_restore", half):
            self.assertIsNone(self.start())
        self.assertIn("no room", self.record["standby_home"]["why"])
        self.assertEqual(tree(self.users), {"seeded.plist": b"seed"})
        self.assertEqual(tree(self.empty), {"seeded.plist": b"seed"})

    def test_data_that_changes_while_it_is_copied_is_not_taken(self) -> None:
        restore = runner.app_data_restore

        def slow(*a: Any, **k: Any) -> dict[str, Any]:  # noqa: ANN401
            out = restore(*a, **k)
            (self.store / "home/Documents/a.txt").write_bytes(b"newer")
            settle()
            return out

        with mock.patch.object(runner, "app_data_restore", slow):
            self.assertIsNone(self.start())
        self.assertEqual(tree(self.users), {"seeded.plist": b"seed"})

    def test_a_cache_of_the_last_seconds_is_waited_for_by_the_claim(self) -> None:
        os.utime(self.store / "geo-cache/trustd/valid.sqlite3")
        settle()
        self.assertIsNone(self.start())
        self.assertIn("still being written", self.record["standby_home"]["why"])
        self.assertEqual(tree(self.users), {"seeded.plist": b"seed"})

    def test_without_saved_data_nothing_is_done(self) -> None:
        self.args.standby_store = None
        self.assertIsNone(self.start())
        self.assertEqual(self.record, {})


if __name__ == "__main__":
    unittest.main()
