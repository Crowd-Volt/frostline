"""The launch restore of the saved app home (app_data_restore, not staged) writes by descriptor below the device's guest write root:
no component is followed when it is a link that leads out of the home, so a name behind the device's own var link (lsd's folder),
behind a link to a host folder, or at a link left at a file's name is refused or replaced, never written through, and the refused
names are in the returned record. A normal restore still copies files, folders and the links the saved home holds. Then a seed
launch whose saved data was restored keeps no LaunchServices system store. Host-only; run.py from source."""

import importlib.util
import json
import os
import re
import tempfile
import threading
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest import mock

ROOT = Path(__file__).resolve().parents[4]
RUN_PY = ROOT / "runtime/app-runner/run.py"
spec = importlib.util.spec_from_file_location("provider_runner_restore_links", RUN_PY)
assert spec is not None and spec.loader is not None
runner: Any = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)

CANARY = b"# canary: an account file outside the run\n"
STORE = "System-com.apple.LaunchServices-1-v2.csstore"
WAIT = "/frames/lsregister.ready:120:lsregister"
JOBS = "/bin/lsd|com.apple.lsd|lsd:/bin/frostline-lsregister|=|lsregister|/Volumes/SystemRoot/a.app"


def finishes(fn: Callable[[], Any], timeout: float = 10.0) -> tuple[bool, Any]:
    """(finished within TIMEOUT, its result); what FN raised is raised here"""
    box: dict[str, Any] = {}

    def call() -> None:
        try:
            box["r"] = fn()
        except BaseException as e:  # a failed assertion in the thread fails the test
            box["e"] = e

    t = threading.Thread(target=call, daemon=True)
    t.start()
    t.join(timeout)
    if "e" in box:
        raise box["e"]
    return not t.is_alive(), box.get("r")


def tree(top: Path) -> dict[str, bytes | str | None]:
    """every name below TOP: a file's bytes, a link's target, None for a folder"""
    out: dict[str, bytes | str | None] = {}
    for p in sorted(top.rglob("*")):
        rel = str(p.relative_to(top))
        out[rel] = (
            os.readlink(p) if p.is_symlink() else None if p.is_dir() else p.read_bytes()
        )
    return out


class Restore(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.prefix = base / "launch/r/20261213T000000Z-abcd/p"
        self.users = self.prefix / "Users/runner"
        self.lsdb = self.prefix / "shared-resources/var/db/lsd"
        self.lsdb.mkdir(parents=True)
        (self.prefix / "frames").mkdir()
        (self.users / "Library/Preferences").mkdir(parents=True)
        (self.users / "Documents").mkdir()
        (self.users / "Library/Preferences/seed.plist").write_bytes(b"seed")
        os.symlink("../../shared-resources/var", self.users / "var")  # the runner's own
        self.host = base / "host"
        (self.host / "dir").mkdir(parents=True)
        self.canary = self.host / "canary"
        self.canary.write_bytes(CANARY)
        self.store = base / "state/appdata/dev/org.example.app"
        saved = self.store / "home"
        (saved / "Documents/sub").mkdir(parents=True)
        (saved / "Library/Preferences").mkdir(parents=True)
        (saved / "Documents/note.txt").write_bytes(b"saved note")
        (saved / "Documents/sub/deep.txt").write_bytes(b"deep")
        (saved / "Library/Preferences/seed.plist").write_bytes(b"app changed")
        (saved / "Library/Preferences/app.plist").write_bytes(b"app prefs")
        os.symlink("Documents/note.txt", saved / "alias")
        os.symlink(
            "../../shared-resources/var", saved / "var"
        )  # kept as a link by the save
        self.host_before = tree(self.host)

    def restore(self) -> dict[str, Any]:
        done, out = finishes(
            lambda: runner.app_data_restore(
                self.users,
                self.store,
                {"Library/Preferences/seed.plist"},
                str(self.prefix),
            )
        )
        self.assertTrue(done)
        return out

    def assert_contained(self) -> None:
        self.assertEqual(tree(self.host), self.host_before, "nothing outside the run")
        self.assertEqual(sorted(os.listdir(self.lsdb)), [], "nothing in lsd's folder")

    def saved_lsd_folder(self) -> None:
        """a saved home whose var is a folder holding a store file"""
        saved = self.store / "home"
        os.unlink(saved / "var")
        (saved / "var/db/lsd").mkdir(parents=True)
        (saved / "var/db/lsd" / STORE).write_bytes(b"the app's own registration")

    def test_a_plain_restore_copies_files_folders_and_links(self) -> None:
        out = self.restore()
        self.assert_contained()
        self.assertEqual(out["restore"], "restored")
        self.assertEqual((out["files"], out["seed_kept"]), (3, 1))
        self.assertNotIn("refused", out)
        self.assertEqual(
            (self.users / "Documents/note.txt").read_bytes(), b"saved note"
        )
        self.assertEqual((self.users / "Documents/sub/deep.txt").read_bytes(), b"deep")
        self.assertEqual(
            (self.users / "Library/Preferences/app.plist").read_bytes(), b"app prefs"
        )
        self.assertEqual(
            (self.users / "Library/Preferences/seed.plist").read_bytes(), b"seed"
        )
        self.assertEqual(os.readlink(self.users / "alias"), "Documents/note.txt")
        self.assertEqual(os.readlink(self.users / "var"), "../../shared-resources/var")
        self.assertEqual(
            json.loads((self.prefix / ".frostline-appdata.json").read_text())["files"],
            3,
        )

    def test_a_restored_file_keeps_its_date(self) -> None:
        saved = self.store / "home/Documents/note.txt"
        os.utime(saved, (1_700_000_000, 1_700_000_001))
        self.restore()
        self.assertEqual(
            int((self.users / "Documents/note.txt").stat().st_mtime), 1_700_000_001
        )

    def test_files_side_by_side_do_not_open_the_whole_path_again(self) -> None:
        icons = self.store / "home/Library/Caches/a/b/c/d/icons"
        icons.mkdir(parents=True)
        for i in range(200):
            (icons / f"{i}.isdata").write_bytes(b"icon")
        opened: list[Any] = []
        real_open = os.open

        def counted(path: Any, *args: Any, **kwargs: Any) -> int:
            opened.append(path)
            return real_open(path, *args, **kwargs)

        with mock.patch.object(runner.os, "open", counted):
            out = self.restore()
        self.assertEqual((out["restore"], out["files"]), ("restored", 203))
        self.assertLess(len(opened), 300, "one for each file, and the folders once")
        self.assertEqual(opened.count("icons"), 1)

    def saved_icons(self) -> None:
        folder = self.store / "home" / runner.ICON_GROUP / "Library/Caches"
        folder.mkdir(parents=True)
        (folder / "drawn.isdata").write_bytes(b"icon")
        beside = folder.parents[2] / "systemgroup.com.apple.configurationprofiles"
        beside.mkdir()
        (beside / "f").write_bytes(b"its own")

    def test_the_drawn_icons_of_the_last_start_do_not_come_back(self) -> None:
        self.saved_icons()
        out = self.restore()
        self.assertEqual((out["restore"], out["files"]), ("restored", 4))
        self.assertFalse((self.users / runner.ICON_GROUP).exists())
        beside = self.users / runner.ICON_GROUP.parent
        self.assertEqual(
            os.listdir(beside), ["systemgroup.com.apple.configurationprofiles"]
        )

    def test_the_old_folders_of_the_scenes_do_not_come_back(self) -> None:
        """each start until 0.5.1 left one, named after a process; everything else in there is the app's or UIKit's"""
        kept = "Library/Saved Application State/org.example.app.savedState"
        old = "org.ios-linux-lab.host.%d.1.legacy"
        gone = [f"{kept}/{old % n}" for n in (7, 4711, 99999)]
        gone.append(f"{kept}/{old % 8}.4712")  # the app under a UI test
        stay = [
            f"{kept}/org.ios-linux-lab.host.scene",
            f"{kept}/KnownSceneSessions",
            f"{kept}/org.ios-linux-lab.host.legacy",  # no number
            f"{kept}/my-{old % 7}",
            f"Documents/{old % 7}",  # the app's own, by whatever name
            f"Library/Saved Application State/{old % 7}",
        ]
        for name in gone + stay:
            (self.store / "home" / name).mkdir(parents=True)
            (self.store / "home" / name / "data.data").write_bytes(name.encode())
        out = self.restore()
        self.assertEqual((out["restore"], out["old_scenes"]), ("restored", 4))
        for name in gone:
            self.assertFalse((self.users / name).exists(), name)
        for name in stay:
            self.assertEqual(
                (self.users / name / "data.data").read_bytes(), name.encode()
            )
        self.assert_contained()

    def test_a_scene_is_kept_by_one_name(self) -> None:
        """UIKit finds what an app stored in its scene only if the host gives the scene the same name at every start and the start
        context says that the scene of this name still stands: else it deletes what was kept"""
        host = (ROOT / "runtime/arm-frontboard-provider/host_scene.m").read_text()
        context = (
            ROOT / "runtime/arm-uis-initialization/initialization.m"
        ).read_text()
        names = re.findall(
            r'#define KEPT_SCENE "([^"%]+)"',
            (ROOT / "runtime/arm-display/kept_scene.h").read_text(),
        )
        self.assertEqual(len(names), 1)
        saved = (ROOT / "canon/stack/tools/appdata.py").read_text()
        self.assertIn(f"KEPT_SCENE = '{names[0]}'", saved)
        self.assertNotIn("#define KEPT_SCENE", host + context)
        self.assertIsNone(runner.OLD_SCENE.fullmatch(names[0]))
        self.assertEqual(
            host.count("@selector(setPersistenceIdentifier:),@KEPT_SCENE)"), 1
        )
        self.assertEqual(
            context.count("persistedSceneIdentifiers:[NSSet setWithObject:@KEPT_SCENE]"),
            1,
        )

    def test_a_link_inside_the_home_is_followed_within_it(self) -> None:
        group = self.users / "Containers/Shared/AppGroup/U1"
        group.mkdir(parents=True)
        (self.users / "Library/Group Containers").mkdir()
        os.symlink(
            "../../Containers/Shared/AppGroup/U1",
            self.users / "Library/Group Containers/group.x",
        )
        saved = self.store / "home/Library/Group Containers/group.x"
        saved.mkdir(parents=True)
        (saved / "f").write_bytes(b"group file")
        out = self.restore()
        self.assert_contained()
        self.assertEqual(out["restore"], "restored")
        self.assertEqual((group / "f").read_bytes(), b"group file")
        self.assertTrue((self.users / "Library/Group Containers/group.x").is_symlink())

    def test_a_saved_folder_behind_the_device_var_link_is_refused(self) -> None:
        self.saved_lsd_folder()
        out = self.restore()
        self.assert_contained()
        self.assertEqual(out["restore"], "restored")
        self.assertEqual(
            out["refused_paths"],
            ["var", "var/db", "var/db/lsd", "var/db/lsd/" + STORE],
        )
        self.assertEqual(out["refused"], 4)
        self.assertEqual(os.readlink(self.users / "var"), "../../shared-resources/var")
        self.assertEqual(
            (self.users / "Documents/note.txt").read_bytes(), b"saved note"
        )

    def test_a_var_link_to_a_host_folder_is_refused(self) -> None:
        self.saved_lsd_folder()
        os.unlink(self.users / "var")
        os.symlink(self.host / "dir", self.users / "var")
        out = self.restore()
        self.assert_contained()
        self.assertEqual(out["restore"], "restored")
        self.assertEqual(out["refused"], 4)

    def test_a_real_var_folder_takes_the_files_inside_the_home(self) -> None:
        self.saved_lsd_folder()
        os.unlink(self.users / "var")
        (self.users / "var").mkdir()
        out = self.restore()
        self.assert_contained()
        self.assertEqual(out["restore"], "restored")
        self.assertNotIn("refused", out)
        self.assertEqual(
            (self.users / "var/db/lsd" / STORE).read_bytes(),
            b"the app's own registration",
        )

    def test_a_link_at_a_deeper_folder_is_refused(self) -> None:
        for what in ("host folder", "lsd's folder", "lsd's folder, absolute"):
            with self.subTest(what=what):
                self.setUp()  # each case on a new run
                target = {
                    "host folder": str(self.host / "dir"),
                    "lsd's folder": "../../shared-resources/var/db/lsd",
                    "lsd's folder, absolute": str(self.lsdb),
                }[what]
                docs = self.users / "Documents"
                if docs.is_symlink():
                    docs.unlink()
                else:
                    os.rmdir(docs)
                os.symlink(target, docs)
                out = self.restore()
                self.assert_contained()
                self.assertEqual(out["restore"], "restored")
                self.assertEqual(
                    out["refused_paths"],
                    [
                        "Documents",
                        "Documents/note.txt",
                        "Documents/sub",
                        "Documents/sub/deep.txt",
                        "alias",  # its target is behind that link
                    ],
                )
                self.assertEqual(
                    (self.users / "Library/Preferences/app.plist").read_bytes(),
                    b"app prefs",
                )

    def test_a_link_out_of_the_home_at_a_file_name_is_refused(self) -> None:
        for what in ("host file", "lsd's folder"):
            with self.subTest(what=what):
                self.setUp()  # each case on a new run
                note = self.users / "Documents/note.txt"
                target = (
                    self.canary
                    if what == "host file"
                    else Path("../../../shared-resources/var/db/lsd") / STORE
                )
                note.unlink(missing_ok=True)
                os.symlink(target, note)
                out = self.restore()
                self.assert_contained()
                self.assertEqual(out["restore"], "restored")
                self.assertEqual(
                    out["refused_paths"], ["Documents/note.txt", "alias"]
                )  # alias: its target is that link
                self.assertEqual(os.readlink(note), str(target))

    def test_a_saved_link_is_made_again_only_when_its_target_stays_in_the_home(
        self,
    ) -> None:
        saved = self.store / "home"
        (saved / "Library/Caches").mkdir(parents=True)
        out_of_home = {
            "Library/abs": str(self.host / "dir"),
            "Library/up": "../../../../host/dir",
            "Library/L": "../var/db/lsd",
            "Library/middle": "Caches/../../..",
        }
        for rel, target in out_of_home.items():
            os.symlink(target, saved / rel)
        os.symlink("../Documents/note.txt", saved / "Library/note")
        os.symlink("Preferences/app.plist", saved / "Library/prefs")
        out = self.restore()
        self.assert_contained()
        self.assertEqual(out["restore"], "restored")
        self.assertEqual(sorted(out["refused_paths"]), sorted(out_of_home))
        self.assertEqual(out["refused"], len(out_of_home))
        for rel in out_of_home:
            self.assertFalse(os.path.lexists(self.users / rel), rel)
        self.assertEqual(
            os.readlink(self.users / "Library/note"), "../Documents/note.txt"
        )
        self.assertEqual((self.users / "Library/prefs").read_bytes(), b"app prefs")
        self.assertEqual(os.readlink(self.users / "var"), "../../shared-resources/var")

    def test_a_saved_link_with_dot_dot_after_a_name_is_refused(self) -> None:
        """`a` is checked before `z` exists, so `z/..` reads as `Library` then; once `z -> ..` is made, the kernel resolves
        `a` from the home's parent: only a leading run of `..` is allowed"""
        saved = self.store / "home/Library"
        os.symlink("z/../../x", saved / "a")
        os.symlink("..", saved / "z")
        out = self.restore()
        self.assert_contained()
        self.assertEqual(out["refused_paths"], ["Library/a"])
        self.assertFalse(os.path.lexists(self.users / "Library/a"))
        self.assertEqual(os.readlink(self.users / "Library/z"), "..")

    def test_a_fifo_or_hard_link_at_a_file_name_is_replaced(self) -> None:
        for what in ("fifo", "hard link"):
            with self.subTest(what=what):
                self.setUp()  # each case on a new run
                note = self.users / "Documents/note.txt"
                note.unlink(missing_ok=True)
                if what == "fifo":
                    os.mkfifo(note)
                else:
                    os.link(self.users / "Library/Preferences/seed.plist", note)
                out = self.restore()
                self.assert_contained()
                self.assertEqual(out["restore"], "restored")
                self.assertNotIn("refused", out)
                self.assertEqual(note.read_bytes(), b"saved note")
                self.assertEqual(os.lstat(note).st_nlink, 1)
                self.assertEqual(
                    (self.users / "Library/Preferences/seed.plist").read_bytes(),
                    b"seed",
                )

    def test_a_seed_whose_saved_data_was_restored_keeps_no_system_store(self) -> None:
        self.saved_lsd_folder()
        record: dict[str, Any] = {
            "lsd_system_store": runner.lsd_system_store_seed(
                self.prefix, self.lsdb, "k", self.store.parent / "lsd-store/k"
            )
        }
        self.assertNotIn(
            "kept", record["lsd_system_store"]
        )  # the folder was empty then
        record["app_data"] = self.restore()
        env = {"LINUX_DISPLAY_WAIT_READY": WAIT, "LINUX_DISPLAY_DAEMONS": JOBS}
        with mock.patch.object(runner.threading, "Thread") as thread:
            self.assertIsNone(runner.lsd_system_store_start(record, self.prefix, env))
        thread.assert_not_called()
        self.assertIn("saved app data was restored", record["lsd_system_store"]["kept"])
        self.assert_contained()


if __name__ == "__main__":
    unittest.main()
