"""A device's processes run as the simulator's user (501), and lsd at that user reads its per-user store names, not the System
ones it seeds and the account's cache keeps: System-<n> is <n> and SystemDataOnly-System-<n> is SystemDataOnly-<n>. A device at
501 gets each kept System file under its user name, so lsd starts from the kept store (with the app registered) and does not
build its own, and none under a System name, which its lsd never opens. A user name the kept store already holds is not replaced.
lsd's user names are store files, so an app's store kept at 501 carries them, under a key of its own. A seed at 501 writes only the user names: the keeper saves them under the
System names (D355 F5), and a seed at uid 0 keeps only its System names; a device at uid 0 stages what it did before.
Host-only; the runner module is loaded from source."""

import ast
import importlib.util
import os
import tempfile
import unittest
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from unittest import mock

ROOT = Path(__file__).resolve().parents[4]
RUN_PY = ROOT / "runtime/app-runner/run.py"
spec = importlib.util.spec_from_file_location("provider_runner_lsd_user_store", RUN_PY)
assert spec is not None and spec.loader is not None
runner: Any = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)

SYSTEM = (
    "System-com.apple.LaunchServices-1-v2.csstore",
    "SystemDataOnly-System-com.apple.LaunchServices-1-v2.csstore",
)
USER = (
    "com.apple.LaunchServices-1-v2.csstore",
    "SystemDataOnly-com.apple.LaunchServices-1-v2.csstore",
)


def function_source(name: str) -> str:
    text = RUN_PY.read_text()
    fn = next(n for n in ast.parse(text).body if isinstance(n, ast.FunctionDef) and n.name == name)
    return ast.get_source_segment(text, fn) or ""


class UserStore(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.prefix = base / "r/p"
        self.lsdb = self.prefix / "shared-resources/var/db/lsd"
        self.lsdb.mkdir(parents=True)
        self.kept_dir = base / "kept"
        self.kept_dir.mkdir()

    def kept(self, names: tuple[str, ...]) -> list[Path]:
        for name in names:
            (self.kept_dir / name).write_bytes(b"kept " + name.encode())
        return sorted(self.kept_dir.iterdir())

    def stage(self, names: tuple[str, ...], user: bool) -> list[tuple[Path, Path]]:
        return runner.lsd_store_stage(runner.guest_root(self.prefix), self.lsdb, self.kept(names), user=user)

    def test_user_names_of_the_system_names(self) -> None:
        self.assertEqual([runner.lsd_user_name(n) for n in SYSTEM], list(USER))
        for name in (*USER, "com.apple.LaunchServicesAppProtectionStore.plist", "extra.csstore"):
            self.assertIsNone(runner.lsd_user_name(name), name)

    def test_a_device_at_the_user_gets_the_user_names_alone(self) -> None:
        # the folder lies in the device's memory: the System pair cost each device 8.3 MiB that nobody opened
        pairs = self.stage(SYSTEM, user=True)
        self.assertEqual(sorted(os.listdir(self.lsdb)), sorted(USER))
        for system, user in zip(SYSTEM, USER):
            self.assertEqual((self.lsdb / user).read_bytes(), b"kept " + system.encode())
            self.assertFalse((self.lsdb / user).is_symlink())
            self.assertEqual(os.stat(self.lsdb / user).st_mode & 0o777, 0o660)
        self.assertEqual(len(pairs), 2)

    def test_a_device_at_uid_0_gets_only_the_kept_names(self) -> None:
        self.stage(SYSTEM, user=False)
        self.assertEqual(sorted(os.listdir(self.lsdb)), sorted(SYSTEM))

    def test_kept_user_names_are_not_replaced(self) -> None:
        self.stage((*SYSTEM, *USER), user=True)
        self.assertEqual(sorted(os.listdir(self.lsdb)), sorted(USER))
        for name in USER:
            self.assertEqual((self.lsdb / name).read_bytes(), b"kept " + name.encode())

    def test_a_standby_claim_stages_the_user_names_under_its_claim_prefix(self) -> None:
        pairs = runner.lsd_store_stage(runner.guest_root(self.prefix), self.lsdb, self.kept(SYSTEM), ".claim-", user=True)
        self.assertEqual(sorted(b.name for _, b in pairs), sorted(USER))
        self.assertTrue(all(a.name == ".claim-" + b.name for a, b in pairs))

    def test_lsd_user_names_are_store_files(self) -> None:
        for name in (*SYSTEM, *USER):
            (self.lsdb / name).write_bytes(b"x")
        (self.lsdb / "com.apple.LaunchServicesAppProtectionStore.plist").write_bytes(b"x")
        (self.lsdb / "com.apple.LaunchServices-1-v2.csstore~).tmp.csstore").write_bytes(b"x")
        listed = runner.lsd_guest_store(runner.guest_root(self.prefix), self.lsdb)
        self.assertEqual([n for n, _, _ in listed], sorted((*SYSTEM, *USER)))

    def test_an_app_store_kept_at_the_user_has_a_key_of_its_own(self) -> None:
        app = Path(tempfile.mkdtemp(dir=self.kept_dir.parent)) / "a.app"
        app.mkdir()
        (app / "Info.plist").write_bytes(
            b'<?xml version="1.0"?><plist version="1.0"><dict><key>CFBundleExecutable</key><string>a</string></dict></plist>'
        )
        (app / "a").write_bytes(b"exe")
        root = runner.lsd_app_store_key("k1", app, self.kept_dir)
        self.assertEqual(runner.lsd_app_store_key("k1", app, self.kept_dir, user=False), root)
        self.assertNotEqual(runner.lsd_app_store_key("k1", app, self.kept_dir, user=True), root)

    def keep_app(self, names: list[str], user: bool) -> list[str]:
        """what the keeper of an app's store saves when lsd writes NAMES at its first look"""
        (self.prefix / "frames").mkdir(exist_ok=True)
        (self.prefix / "frames/lsregister.ready").write_bytes(b"failed=0")
        adir = self.kept_dir.parent / f"cache/app-{user}"

        def write(_seconds: float) -> None:
            while names:
                (self.lsdb / names.pop()).write_bytes(b"registered " + str(user).encode())

        with mock.patch.object(runner.time, "sleep", write):
            runner.lsd_app_store_keep(self.prefix, self.lsdb, adir, "a", "/x/A.app", 0.5, user=user)
        return sorted(f.name for f in runner.lsd_store_files(adir))

    def test_an_app_store_is_kept_from_the_names_that_the_devices_lsd_writes(self) -> None:
        self.assertEqual(self.keep_app([*USER], user=False), [])   # at uid 0 lsd has not written its store yet
        self.assertEqual(self.keep_app([*USER], user=True), sorted(USER))

    def kept_after(self, *steps: Callable[[], object]) -> list[bytes | None]:
        """what is kept of the app's main store file after each of STEPS, each followed by six looks of the keeper"""
        frames, adir, seen, looks = self.prefix / "frames", self.kept_dir.parent / "cache/app", [], iter(range(6 * len(steps)))
        frames.mkdir()

        def sleep(_seconds: float) -> None:
            n = next(looks, None)
            if n is None:
                raise TimeoutError
            if n % 6 == 0:
                if n:
                    seen.append(self.read(adir))
                steps[n // 6]()

        with mock.patch.object(runner.time, "sleep", sleep), self.assertRaises(TimeoutError):
            runner.lsd_app_store_keep(self.prefix, self.lsdb, adir, "a", "/x/A.app", user=True)
            sleep(0)  # it has kept one and ended: the steps that are left change nothing
            raise TimeoutError
        return [*seen, self.read(adir)]

    def read(self, adir: Path) -> bytes | None:
        return (adir / USER[0]).read_bytes() if (adir / USER[0]).exists() else None

    def lsd_writes(self, what: bytes) -> None:
        (self.lsdb / USER[0]).write_bytes(what)

    def ready(self) -> None:
        (self.prefix / "frames/lsregister.ready").write_bytes(b"failed=0")

    def relaunched(self) -> None:
        """what the runner does before the next generation when lsd had not written its last change"""
        (self.prefix / "frames").rename(self.prefix / "frames.g1")
        (self.prefix / "frames").mkdir()
        self.stage(SYSTEM, user=True)

    def test_a_store_that_the_runner_put_back_is_not_kept_as_the_apps(self) -> None:
        # the next launch would start from it with no registration at all, and iOS would not know the app
        self.stage(SYSTEM, user=True)
        kept = self.kept_after(
            self.ready,
            self.relaunched,
            lambda: self.lsd_writes(b"another change of a starting service"),
            lambda: (self.ready(), self.lsd_writes(b"with the app")),
        )
        self.assertEqual(kept, [None, None, None, b"with the app"])

    def test_nothing_is_kept_while_a_change_is_to_come(self) -> None:
        mark = self.lsdb / runner.LSD_UNWRITTEN
        self.stage(SYSTEM, user=True)
        kept = self.kept_after(
            lambda: (self.ready(), mark.touch(), self.lsd_writes(b"without the last change")),
            lambda: (self.lsd_writes(b"whole"), mark.unlink()),
        )
        self.assertEqual(kept, [None, b"whole"])

    def looks(self, *steps: Callable[[], object], wait: float = 900) -> int:
        """the keeper over STEPS, one before each of its looks; how many looks it took until it ended, kept or not"""
        (self.prefix / "frames").mkdir()
        todo, n = list(steps), 0

        def sleep(_seconds: float) -> None:
            nonlocal n
            n += 1
            if n > 40:
                raise TimeoutError
            if todo:
                todo.pop(0)()

        with mock.patch.object(runner.time, "sleep", sleep):
            runner.lsd_app_store_keep(self.prefix, self.lsdb, self.kept_dir.parent / "cache/app", "a", "/x/A.app", wait, user=True)
        return n

    def registering(self) -> None:
        (self.lsdb / runner.LSD_UNWRITTEN).touch()
        self.ready()

    def written(self) -> None:
        self.lsd_writes(b"whole")
        (self.lsdb / runner.LSD_UNWRITTEN).unlink()

    def test_a_store_is_kept_as_soon_as_lsd_took_its_mark_away(self) -> None:
        # a `down` right after the `up` found nothing kept, and every later start registered the app again
        self.stage(SYSTEM, user=True)
        self.assertLessEqual(self.looks(self.registering, self.written), 3)
        self.assertEqual(self.read(self.kept_dir.parent / "cache/app"), b"whole")

    def test_without_a_mark_the_store_has_to_stand_still(self) -> None:
        self.stage(SYSTEM, user=True)
        self.assertGreaterEqual(self.looks(lambda: (self.ready(), self.lsd_writes(b"whole"))), 4)
        self.assertEqual(self.read(self.kept_dir.parent / "cache/app"), b"whole")

    def test_a_mark_from_before_the_registration_says_nothing(self) -> None:
        self.stage(SYSTEM, user=True)
        mark = self.lsdb / runner.LSD_UNWRITTEN
        n = self.looks(mark.touch, lambda: (self.lsd_writes(b"of a service"), mark.unlink()), lambda: (self.ready(), self.lsd_writes(b"whole")))
        self.assertGreaterEqual(n, 6)
        self.assertEqual(self.read(self.kept_dir.parent / "cache/app"), b"whole")

    def test_a_mark_from_before_a_relaunch_says_nothing(self) -> None:
        self.stage(SYSTEM, user=True)
        self.looks(
            self.registering,
            lambda: ((self.lsdb / runner.LSD_UNWRITTEN).unlink(), self.relaunched()),
            lambda: (self.ready(), self.lsd_writes(b"one file of two")),
            lambda: self.lsd_writes(b"whole"),
        )
        self.assertEqual(self.read(self.kept_dir.parent / "cache/app"), b"whole")

    def test_a_store_that_always_moves_is_copied_a_few_times_only(self) -> None:
        # an app that touches a store file during each copy had the runner copy 128 MiB again and again, for as long as the phone was up
        self.stage(SYSTEM, user=True)
        real, copies, naps = runner.lsd_store_save, [], []

        def save(*args: Any, **kw: Any) -> None:
            copies.append(1)
            self.lsd_writes(b"again" * (1 + len(copies) % 2) + str(len(copies)).encode())
            real(*args, **kw)

        def nap(seconds: float) -> None:
            naps.append(seconds)
            if len(naps) == 1:
                self.registering()
            elif len(naps) == 2:
                self.written()
            elif len(naps) > 400:
                raise TimeoutError

        (self.prefix / "frames").mkdir()
        with mock.patch.object(runner, "lsd_store_save", save), mock.patch.object(runner.time, "sleep", nap):
            runner.lsd_app_store_keep(self.prefix, self.lsdb, self.kept_dir.parent / "cache/app", "a", "/x/A.app", user=True)
        self.assertEqual(len(copies), runner.LSD_KEEP_TRIES)
        self.assertIsNone(self.read(self.kept_dir.parent / "cache/app"))
        # and the mark of before says nothing about the later ones: each has to stand still for 1.5 s, looked at in the slow rhythm
        self.assertGreaterEqual(sum(naps[3:]), 1.5 * (runner.LSD_KEEP_TRIES - 1))
        self.assertEqual(runner.LSD_KEEPING, {})

    def test_a_store_that_moves_during_the_copy_is_not_kept(self) -> None:
        # one file of before and one of after would be a store that lsd never wrote
        self.stage(SYSTEM, user=True)
        real, moved = runner.guest_open, []

        def guest_open(d: int, name: str, path: Path) -> Any:
            out = real(d, name, path)
            if path.parent == self.lsdb and not moved:
                moved.append(name)
                for lsds in USER:
                    new = self.lsdb / "new~"   # as lsd does it: a new file that takes the name
                    new.write_bytes(b"whole, and more")
                    new.replace(self.lsdb / lsds)
            return out

        with mock.patch.object(runner, "guest_open", guest_open):
            self.looks(self.registering, self.written)
        self.assertTrue(moved)
        kept = runner.lsd_store_files(self.kept_dir.parent / "cache/app")
        self.assertEqual([(f.name, f.read_bytes()) for f in kept], [(name, b"whole, and more") for name in sorted(USER)])
        self.assertEqual([p.name for p in (self.kept_dir.parent / "cache").iterdir()], ["app"])   # nothing half made is left

    def at_the_end(self, *steps: Callable[[], object], pause: float = 0.05) -> tuple[float, bytes | None]:
        """how long the runner's end waits for the keeper while STEPS happen, PAUSE s apart, and what is kept then"""
        (self.prefix / "frames").mkdir()
        adir = self.kept_dir.parent / "cache/app"
        t = runner.threading.Thread(target=runner.lsd_app_store_keep, daemon=True, kwargs={"deadline_s": 3, "user": True},
                                    args=(self.prefix, self.lsdb, adir, "a", "/x/A.app"))
        self.registering()
        t.start()
        self.addCleanup(t.join)
        until = runner.time.monotonic() + 3
        while not any(runner.LSD_KEEPING.values()) and runner.time.monotonic() < until:
            runner.time.sleep(0.01)
        later = [runner.threading.Timer(pause * (i + 1), step) for i, step in enumerate(steps)]
        for x in later:
            x.start()
            self.addCleanup(x.join)
        t0 = runner.time.monotonic()
        runner.lsd_keep_ends()
        return runner.time.monotonic() - t0, self.read(adir)

    def test_the_end_waits_for_a_store_that_is_about_to_be_written(self) -> None:
        self.stage(SYSTEM, user=True)
        waited, kept = self.at_the_end(self.written, pause=0.2)
        self.assertEqual(kept, b"whole")
        self.assertLess(waited, runner.LSD_END_S)

    def test_the_end_does_not_wait_longer_than_its_bound(self) -> None:
        # a mark that stays (lsd hangs, or the app laid it): the stop goes on, and nothing is kept
        self.stage(SYSTEM, user=True)
        waited, kept = self.at_the_end()
        self.assertIsNone(kept)
        self.assertLess(waited, runner.LSD_END_S + 0.3)
        self.assertLess(runner.LSD_END_S, 1.0)   # frostline_unit.end_runner waits that long for the runner's word

    def test_the_end_waits_for_nothing_when_nothing_is_to_come(self) -> None:
        t0 = runner.time.monotonic()
        runner.lsd_keep_ends()
        self.assertLess(runner.time.monotonic() - t0, 0.05)

    def test_the_runners_word_comes_after_the_keeper(self) -> None:
        # the stop kills the phone as soon as it reads CONTROL/ended
        control, seen = self.kept_dir, []
        with mock.patch.object(runner.signal, "signal") as handler, mock.patch.object(runner.signal, "pthread_sigmask"):
            runner.end_on_term(control)
            ended = handler.call_args.args[1]
            with mock.patch.object(runner, "lsd_keep_ends", lambda: seen.append((control / "ended").exists())), mock.patch.object(runner.os, "kill"):
                ended(15, None)
        self.assertEqual(seen, [False])
        self.assertTrue((control / "ended").exists())

    def test_a_kept_store_that_is_not_whole_is_not_used(self) -> None:
        # the machine lost its power after the folder had its name and before its files were on the disk
        self.stage(SYSTEM, user=True)
        self.looks(self.registering, self.written)
        adir = self.kept_dir.parent / "cache/app"
        names = {f.name for f in runner.lsd_store_files(adir)}
        self.assertEqual({f.name for f in runner.lsd_store_whole(adir)}, names)
        (adir / USER[0]).write_bytes(b"")
        self.assertEqual(runner.lsd_store_whole(adir), {})
        self.assertFalse(adir.exists())   # so the next start can keep a whole one
        self.assertEqual(runner.lsd_store_whole(adir), {})

    def test_a_folder_without_its_record_goes(self) -> None:
        # it blocks each later save of the same app: a save never replaces a folder
        adir = self.kept_dir.parent / "cache/app"
        adir.mkdir(parents=True)
        (adir / USER[0]).write_bytes(b"half")
        self.assertEqual(runner.lsd_store_whole(adir), {})
        self.assertFalse(adir.exists())
        self.assertEqual(runner.lsd_store_whole(self.kept_dir.parent / "nowhere/app"), {})
        self.assertFalse((self.kept_dir.parent / "nowhere").exists())   # a look makes nothing

    def test_a_broken_store_is_judged_again_under_the_lock(self) -> None:
        # two starts find the same broken store: the second must not take away the whole one that came in the first one's place
        self.stage(SYSTEM, user=True)
        self.looks(self.registering, self.written)
        adir = self.kept_dir.parent / "cache/app"
        good = {f.name: f.read_bytes() for f in adir.iterdir()}
        (adir / USER[0]).write_bytes(b"")
        real = runner.lsd_stores_lock

        @runner.contextmanager
        def lock(root: Path) -> Iterator[None]:
            with real(root):
                for name, data in good.items():
                    (adir / name).write_bytes(data)
                yield

        with mock.patch.object(runner, "lsd_stores_lock", lock):
            self.assertEqual({f.name for f in runner.lsd_store_whole(adir)}, set(USER))
        self.assertTrue(adir.is_dir())

    def test_a_broken_store_stays_while_another_start_has_the_lock(self) -> None:
        adir = self.kept_dir.parent / "cache/app"
        adir.mkdir(parents=True)
        with mock.patch.object(runner, "LSD_STORES_LOCK_S", 0.05), runner.lsd_stores_lock(adir.parent):
            self.assertEqual(runner.lsd_store_whole(adir), {})
        self.assertTrue(adir.is_dir())

    def test_a_kept_store_that_goes_meanwhile_counts_as_none(self) -> None:
        # the cleanup took it away between the look and the copy: the phone starts from the system's store, whole, and registers the app
        system = self.kept(SYSTEM)
        gone = [*self.kept(SYSTEM)[:1], self.kept_dir / "com.apple.LaunchServices-1-v2.csstore"]
        groot = runner.guest_root(self.prefix)
        self.assertFalse(runner.lsd_app_store_stage(groot, self.lsdb, gone, system, user=True))
        self.assertEqual({f.name: f.read_bytes() for f in self.lsdb.iterdir()},
                         {u: b"kept " + n.encode() for n, u in zip(SYSTEM, USER)})
        self.assertTrue(runner.lsd_app_store_stage(groot, self.lsdb, system, system, user=True))

    def test_a_claims_staging_that_fails_leaves_nothing(self) -> None:
        groot = runner.guest_root(self.prefix)
        with self.assertRaises(FileNotFoundError):
            runner.lsd_store_stage(groot, self.lsdb, [*self.kept(SYSTEM), self.kept_dir / "gone.csstore"], ".claim-", user=False)
        self.assertEqual(list(self.lsdb.iterdir()), [])

    def test_a_claim_keeps_what_the_phones_lsd_writes(self) -> None:
        # a phone at the user writes the user names; a keeper that looked for the others never kept one
        for root in (False, True):
            with self.subTest(guest_root=root), mock.patch.object(runner, "standby_lsd_cache", return_value=(self.kept_dir / "none", "k")), \
                    mock.patch.object(runner.threading, "Thread") as thread:
                args = mock.Mock(guest_root=root)
                self.assertTrue(runner.standby_lsd_keep(args, {}, self.kept_dir, self.kept_dir, self.prefix))
                self.assertEqual(thread.call_args.kwargs["kwargs"], {"user": not root})

    def test_system_names_of_the_user_names(self) -> None:
        self.assertEqual([runner.lsd_system_name(n) for n in USER], list(SYSTEM))
        for name in (*SYSTEM, "com.apple.LaunchServicesAppProtectionStore.plist", "extra.csstore"):
            self.assertIsNone(runner.lsd_system_name(name), name)

    def keep(self, names: tuple[str, ...], user: bool) -> tuple[dict[str, Any], Path]:
        """the seed keeper over an lsd folder holding NAMES, lsd booted and nothing registered"""
        (self.prefix / "frames").mkdir()
        (self.prefix / "frames" / runner.LSD_BOOTED).write_bytes(b"")
        for name in names:
            (self.lsdb / name).write_bytes(b"seeded " + name.encode())
        cdir = self.kept_dir.parent / "cache" / "k"
        record: dict[str, Any] = {"lsd_system_store": {"source": "seed", "key": "k", "cache": str(cdir)}}
        runner.lsd_system_store_keep(self.prefix, self.lsdb, record, runner.time.monotonic(), 10, runner.threading.Event(), user)
        return record["lsd_system_store"], cdir

    def test_a_seed_at_the_user_is_kept_under_the_system_names(self) -> None:
        rec, cdir = self.keep(USER, user=True)
        self.assertEqual(rec["kept"], "kept")
        self.assertEqual(sorted(f.name for f in runner.lsd_store_files(cdir)), sorted(SYSTEM))
        for system, user in zip(SYSTEM, USER):
            self.assertEqual((cdir / system).read_bytes(), b"seeded " + user.encode())
        # the next device at the user stages them back under the names its lsd wrote, with the bytes it wrote
        runner.lsd_store_stage(runner.guest_root(self.prefix), self.lsdb, runner.lsd_store_files(cdir), user=True)
        for user in USER:
            self.assertEqual((self.lsdb / user).read_bytes(), b"seeded " + user.encode())

    def test_a_seed_at_uid_0_keeps_only_the_system_names(self) -> None:
        rec, cdir = self.keep((*SYSTEM, *USER), user=False)
        self.assertEqual(rec["kept"], "kept")
        self.assertEqual(sorted(f.name for f in runner.lsd_store_files(cdir)), sorted(SYSTEM))
        for name in SYSTEM:
            self.assertEqual((cdir / name).read_bytes(), b"seeded " + name.encode())

    def test_the_seed_keeper_follows_the_device_user(self) -> None:
        self.assertIn("lsd_system_store_start(record, prefix, env, user=not args.guest_root)", function_source("_generations"))

    def test_every_stage_and_app_key_follows_the_device_user(self) -> None:
        main = function_source("main")
        self.assertEqual(main.count("lsd_store_stage(guest_root(prefix), lsdb, "), 1)
        self.assertEqual(main.count("lsd_app_store_stage(guest_root(prefix), lsdb, acached, cached, "), 2)   # the second: what a warm phone starts with
        self.assertEqual(main.count("user=not args.guest_root)"), 5)   # the three stages, the app keys of a launch and of a warm phone
        self.assertIn("kwargs={'user': not args.guest_root}, daemon=True).start()", main)   # the app store's keeper
        self.assertIn("'.claim-',\n", function_source("_generations"))
        for fn in ("_generations", "standby_lsd_cache"):
            self.assertIn("user=not args.guest_root)", function_source(fn), fn)


if __name__ == "__main__":
    unittest.main()
