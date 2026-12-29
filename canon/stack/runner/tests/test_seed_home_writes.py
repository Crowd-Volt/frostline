"""The launch seed of the device home writes by folder fd below the guest write root, as every later write to the home does: a
link at a folder the seed makes stops it, a link at a preference file the seed writes is replaced, never written through, and
the seed's snapshot of the home lists a link as a link and never waits on a FIFO. A plain seed gives the usual folders and
preferences. Host-only; run.py from source."""

import argparse
import importlib.util
import os
import plistlib
import tempfile
import threading
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest import mock

ROOT = Path(__file__).resolve().parents[4]
RUN_PY = ROOT / "runtime/app-runner/run.py"
spec = importlib.util.spec_from_file_location("provider_runner_seed_home", RUN_PY)
assert spec is not None and spec.loader is not None
runner: Any = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)

BID = "org.example.app"
PREFS = "Library/Preferences"


def finishes(fn: Callable[[], Any], timeout: float = 10.0) -> tuple[bool, Any]:
    """(finished within TIMEOUT, its result or the exception it raised)"""
    box: list[Any] = []

    def call() -> None:
        try:
            box.append(fn())
        except BaseException as e:  # noqa: BLE001 - handed to the test
            box.append(e)

    t = threading.Thread(target=call, daemon=True)
    t.start()
    t.join(timeout)
    return bool(box), box[0] if box else None


def tree(top: Path) -> dict[str, bytes | str | None]:
    out: dict[str, bytes | str | None] = {}
    for p in sorted(top.rglob("*")):
        out[str(p.relative_to(top))] = (
            os.readlink(p) if p.is_symlink() else None if p.is_dir() else p.read_bytes()
        )
    return out


class SeedHome(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.prefix = base / "launch/r/20261213T000000Z-abcd/p"
        self.anchor = self.prefix.parent
        self.home = self.prefix / "Users/runner"
        self.home.mkdir(parents=True)
        (self.prefix / "shared-resources").mkdir()
        self.outside = base / "outside"
        self.outside.mkdir()
        (self.outside / "kept.plist").write_bytes(b"outside file")
        self.before = tree(self.outside)
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        for k in ("FROSTLINE_KEYBOARD_INTRO", "FROSTLINE_DEVICE_KEYBOARDS"):
            os.environ.pop(k, None)
            os.environ.pop("FROSTLINE_CHILD_ENV_" + k, None)

    def args(self, language: str | None = "en-US") -> argparse.Namespace:
        return argparse.Namespace(
            device_language=language,
            device_locale="en_US",
            device_locale_force=False,
            app_data_store=None,
        )

    def folders(self, ssrd: bool = True) -> None:
        runner.seed_home_folders(self.anchor, self.prefix, BID, ssrd, True)

    def assert_outside_untouched(self) -> None:
        self.assertEqual(tree(self.outside), self.before)

    def test_a_plain_seed_makes_the_usual_folders_and_preferences(self) -> None:
        self.folders()
        record: dict[str, Any] = {}
        runner.seed_home_preferences(self.anchor, self.home, self.args(), record)
        self.assertEqual(os.readlink(self.home / "var"), "../../shared-resources/var")
        self.assertTrue(
            (
                self.prefix / "shared-resources/var/db/com.apple.dt.automationmode"
            ).is_dir()
        )
        for rel in (
            PREFS,
            "Library/Caches/" + BID,
            f"Library/Application Support/{BID}/RCTAsyncLocalStorage_V1",
            "Documents",
            "tmp",
            "Media",
            "Library/Shortcuts",
        ):
            self.assertTrue((self.home / rel).is_dir(), rel)
        # Photos' literal /var/mobile/Media is the saved home's Media
        link = self.prefix / "var/mobile/Media"
        self.assertEqual(os.readlink(link), "../../Users/runner/Media")
        self.assertEqual(link.resolve(), (self.home / "Media").resolve())
        gp = plistlib.loads(
            (self.home / PREFS / ".GlobalPreferences.plist").read_bytes()
        )
        self.assertEqual(gp["AppleLanguages"], ["en-US"])
        self.assertEqual(gp["AppleKeyboards"], ["en_US@sw=QWERTY;hw=Automatic"])
        self.assertEqual(
            sorted(record),
            ["device_keyboards_seed", "device_locale_seed", "keyboard_intro_seed"],
        )
        self.assertEqual(
            plistlib.loads((self.home / runner.DICTATION_PLIST).read_bytes()),
            runner.DICTATION_SEED,
        )

    def test_a_link_at_a_folder_the_seed_makes_is_not_followed(self) -> None:
        for what in ("Library", "var (no shared resources)"):
            with self.subTest(what=what):
                self.setUp()
                name = "Library" if what == "Library" else "var"
                os.symlink(self.outside, self.home / name)
                done, got = finishes(
                    lambda what=what: self.folders(ssrd=what == "Library")
                )
                self.assertTrue(done)
                self.assert_outside_untouched()
                self.assertIsInstance(got, OSError)

    def test_a_link_where_the_photos_link_goes_is_not_followed(self) -> None:
        for name in ("var", "var/mobile"):
            with self.subTest(name=name):
                self.setUp()
                (self.prefix / name).parent.mkdir(parents=True, exist_ok=True)
                os.symlink(self.outside, self.prefix / name)
                done, got = finishes(self.folders)
                self.assertTrue(done)
                self.assert_outside_untouched()
                self.assertIsInstance(got, OSError)

    def test_a_link_at_a_preference_file_is_replaced_not_written_through(self) -> None:
        cases = {
            "dictation": (runner.DICTATION_PLIST, "kept.plist", "en-US"),
            "keyboard intro": (
                PREFS + "/com.apple.keyboard.preferences.plist",
                "kb.plist",
                "en-US",
            ),
            "locale": (PREFS + "/.GlobalPreferences.plist", "gp.plist", "en-US"),
            "keyboard set": (PREFS + "/.GlobalPreferences.plist", "gp.plist", None),
        }
        for what, (rel, target, language) in cases.items():
            with self.subTest(what=what):
                self.setUp()
                self.folders()
                os.symlink(self.outside / target, self.home / rel)
                done, got = finishes(
                    lambda language=language: runner.seed_home_preferences(
                        self.anchor, self.home, self.args(language), {}
                    )
                )
                self.assertTrue(done)
                self.assertIsInstance(got, str)
                self.assert_outside_untouched()
                if (
                    what != "keyboard intro"
                ):  # a name is there: the intro is left as it is
                    self.assertFalse((self.home / rel).is_symlink(), what)

    def test_device_preferences_never_write_through_a_link(self) -> None:
        for what in ("device user", "managed"):
            with self.subTest(what=what):
                self.setUp()
                self.folders()
                if what == "device user":
                    os.symlink(
                        self.outside / "a11y.plist",
                        self.home / PREFS / "com.apple.Accessibility.plist",
                    )
                else:
                    (self.prefix / "Library").mkdir()
                    os.symlink(
                        self.outside, self.prefix / "Library/Managed Preferences"
                    )
                done, got = finishes(
                    lambda: runner.seed_device_preferences(
                        self.prefix,
                        "com.apple.Accessibility",
                        {"KeyRepeatEnabled": False},
                    )
                )
                self.assertTrue(done)
                self.assert_outside_untouched()
                if what == "device user":
                    self.assertEqual(
                        plistlib.loads(
                            (
                                self.home / PREFS / "com.apple.Accessibility.plist"
                            ).read_bytes()
                        ),
                        {"KeyRepeatEnabled": False},
                    )
                else:
                    self.assertIsInstance(got, OSError)

    def test_a_saved_copy_behind_a_saved_link_is_not_read(self) -> None:
        """the saved home keeps the app's links as links: one at Library is not followed out of the store"""
        planted = self.outside / "Preferences"
        planted.mkdir()
        for name, value in (
            (".GlobalPreferences.plist", {"AppleLanguages": ["xx"]}),
            ("com.apple.Accessibility.plist", {"Planted": True}),
        ):
            (planted / name).write_bytes(plistlib.dumps(value))
        store = self.prefix.parents[3] / "state/appdata/dev" / BID
        (store / "home").mkdir(parents=True)
        os.symlink(self.outside, store / "home/Library")
        self.folders()
        record: dict[str, Any] = {}
        args = self.args()
        args.app_data_store = store
        runner.seed_home_preferences(self.anchor, self.home, args, record)
        self.assertFalse(record["device_locale_seed"]["from_saved"])
        self.assertEqual(
            record["device_locale_seed"]["value"]["AppleLanguages"], ["en-US"]
        )
        _paths, now = runner.seed_device_preferences(
            self.prefix, "com.apple.Accessibility", {"KeyRepeatEnabled": False}, store
        )
        self.assertEqual(now, {"KeyRepeatEnabled": False})

    def test_a_large_saved_copy_is_used_up_to_the_cap_and_named_past_it(self) -> None:
        store = self.prefix.parents[3] / "state/appdata/dev" / BID
        saved = store / "home" / PREFS
        saved.mkdir(parents=True)
        self.folders()
        for size, used in ((2 << 20, True), (runner.SEED_PLIST_MAX + 1, False)):
            with self.subTest(size=size):
                for name in (
                    ".GlobalPreferences.plist",
                    "com.apple.Accessibility.plist",
                ):
                    (self.home / PREFS / name).unlink(
                        missing_ok=True
                    )  # the device's own file from the case before
                blob = {"AppleLanguages": ["fr-FR"], "Blob": b"x" * size}
                (saved / ".GlobalPreferences.plist").write_bytes(
                    plistlib.dumps(blob, fmt=plistlib.FMT_BINARY)
                )
                (saved / "com.apple.Accessibility.plist").write_bytes(
                    plistlib.dumps(
                        {"Kept": True, "Blob": b"x" * size}, fmt=plistlib.FMT_BINARY
                    )
                )
                record: dict[str, Any] = {}
                args = self.args()
                args.app_data_store = store
                runner.seed_home_preferences(self.anchor, self.home, args, record)
                refused: list[dict[str, str]] = []
                _paths, now = runner.seed_device_preferences(
                    self.prefix,
                    "com.apple.Accessibility",
                    {"KeyRepeatEnabled": False},
                    store,
                    refused=refused,
                )
                self.assertEqual(record["device_locale_seed"]["from_saved"], used)
                self.assertEqual(now.get("Kept"), True if used else None)
                named = [
                    r["path"]
                    for r in record.get("saved_preferences_refused", []) + refused
                ]
                self.assertEqual(
                    sorted(set(named)),
                    []
                    if used
                    else sorted(
                        {
                            str(saved / ".GlobalPreferences.plist"),
                            str(saved / "com.apple.Accessibility.plist"),
                        }
                    ),
                )

    def test_the_keychain_folder_is_made_by_folder_fd(self) -> None:
        self.folders()
        runner.seed_keychain_folder(self.anchor, self.home)
        self.assertTrue((self.home / "Library/Keychains").is_dir())
        self.setUp()
        os.symlink(self.outside, self.home / "Library")
        with self.assertRaises(OSError):
            runner.seed_keychain_folder(self.anchor, self.home)
        self.assert_outside_untouched()

    def trust_module(self) -> Path:
        module = self.outside.parent / "trust_module.py"
        module.write_text(
            "STORE_REL = 'private/var/protected/trustd/private/TrustStore.sqlite3'\n"
            "def seed_store(roots_dir):\n"
            "    return (b'store', {'roots': roots_dir})\n"
        )
        return module

    def test_the_trust_store_is_written_by_folder_fd(self) -> None:
        got = runner.seed_trust_store(
            self.anchor, self.home, "roots", self.trust_module()
        )
        self.assertEqual(got, {"roots": "roots"})
        store = self.home / "private/var/protected/trustd/private/TrustStore.sqlite3"
        self.assertEqual(store.read_bytes(), b"store")
        self.assertEqual(store.stat().st_mode & 0o777, 0o600)
        for name in ("private", "private/var/protected/trustd/private"):
            with self.subTest(link=name):
                self.setUp()
                module = self.trust_module()
                (self.home / name).parent.mkdir(parents=True, exist_ok=True)
                os.symlink(self.outside, self.home / name)
                with self.assertRaises(OSError):
                    runner.seed_trust_store(self.anchor, self.home, "roots", module)
                self.assert_outside_untouched()

    def test_no_root_left_removes_the_store_a_kept_home_brought_back(self) -> None:
        """untrust --all leaves an empty roots folder: the launch drops the store the saved home kept, below the anchor"""
        module = self.outside.parent / "trust_module_empty.py"
        module.write_text(
            "STORE_REL = 'private/var/protected/trustd/private/TrustStore.sqlite3'\n"
            "def seed_store(roots_dir):\n"
            "    return None\n"
        )
        store = self.home / "private/var/protected/trustd/private/TrustStore.sqlite3"
        store.parent.mkdir(parents=True)
        store.write_bytes(b"the roots of an earlier launch")
        self.assertIsNone(
            runner.seed_trust_store(self.anchor, self.home, "roots", module)
        )
        self.assertFalse(store.exists())
        self.assertIsNone(
            runner.seed_trust_store(self.anchor, self.home, "roots", module)
        )
        self.setUp()
        os.symlink(self.outside, self.home / "private")
        with self.assertRaises(OSError):
            runner.seed_trust_store(self.anchor, self.home, "roots", module)
        self.assert_outside_untouched()

    def test_the_users_seed_copy_is_made_by_folder_fd(self) -> None:
        run = self.anchor
        seed = [
            (Path("Library"), None),
            (Path("Library/a.plist"), b"a"),
            (Path("Library/l"), "elsewhere"),
        ]
        runner.copy_users_seed(run, seed)
        self.assertEqual(
            tree(run / "users-seed"), {"Library": None, "Library/a.plist": b"a"}
        )
        for name in ("users-seed", "users-seed/Library"):
            with self.subTest(link=name):
                self.setUp()
                run = self.anchor
                (run / name).parent.mkdir(parents=True, exist_ok=True)
                os.symlink(self.outside, run / name)
                with self.assertRaises(OSError):
                    runner.copy_users_seed(run, seed)
                self.assert_outside_untouched()

    def test_the_seed_snapshot_lists_links_and_never_waits_on_a_fifo(self) -> None:
        self.folders()
        (self.home / PREFS / "seed.plist").write_bytes(b"seed")
        os.symlink(self.outside, self.home / "Documents/out")
        got = dict(runner.guest_tree(self.anchor, self.home))
        self.assertEqual(got[Path("var")], "../../shared-resources/var")
        self.assertEqual(got[Path("Documents/out")], str(self.outside))
        self.assertEqual(got[Path(PREFS, "seed.plist")], b"seed")
        self.assertNotIn(Path("Documents/out/kept.plist"), got)
        self.assertNotIn(Path("var/db"), got)
        os.mkfifo(self.home / "tmp/pipe")
        done, got = finishes(lambda: runner.guest_tree(self.anchor, self.home))
        self.assertTrue(done, "the snapshot waited on a FIFO")
        self.assertIsInstance(got, OSError)


if __name__ == "__main__":
    unittest.main()
