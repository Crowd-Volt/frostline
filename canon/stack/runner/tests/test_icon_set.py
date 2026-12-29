"""The runtime's drawn icons (run.py ICON_GROUP): what the icon service drew on a phone that ran only the runtime's own app is kept once and
handed to every phone that starts such an app. Which launches take part, that a set is whole or gone, that it only grows, and that two phones,
a hostile folder or a power cut do not spoil it. Host-only; run.py from source. On a phone only: that the service goes on from the folder."""

import fcntl
import hashlib
import importlib.util
import json
import os
import plistlib
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

ROOT = Path(__file__).resolve().parents[4]
spec = importlib.util.spec_from_file_location(
    "provider_runner_icon_set", ROOT / "runtime/app-runner/run.py"
)
assert spec is not None and spec.loader is not None
runner: Any = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)
RUNNER = (ROOT / "runtime/app-runner/run.py").read_text()

BUILD = "99A1"
FOLDER = "AAC9190B-60DB-3982-912A-39B05E76299D"
LAYER = {"libFrostlineIndiumMetal.dylib": "aa", "scope": "s", "env": "e"}


def picture(n: int) -> str:
    return f"{n:08X}-60DB-3982-912A-39B05E76299D.isdata"


class IconSet(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "protected/icon-sets"
        self.root.mkdir(parents=True)
        self.layer = self.base / "layer"
        self.app = self.layer / "RuntimeRoot/Applications/Preferences.app"
        self.app.mkdir(parents=True)
        (self.app / "Info.plist").write_bytes(b"plist")
        (self.app / "Preferences").write_bytes(b"code")
        (self.app / "Assets.car").write_bytes(b"pictures")
        (self.app / "Base.lproj").mkdir()
        (self.app / "Alias").symlink_to("Info.plist")
        version = (
            self.layer / "RuntimeRoot/System/Library/CoreServices/SystemVersion.plist"
        )
        version.parent.mkdir(parents=True)
        version.write_bytes(
            plistlib.dumps({"ProductBuildVersion": BUILD, "ProductVersion": "26.5"})
        )
        self.version = version
        self.args = SimpleNamespace(
            icon_sets=self.root,
            xct=None,
            runtime_base_layer=self.layer,
            runtime_base_layer_receipt="r1",
            screen_scale=3,
            user_interface_style=None,
            device_language=None,
        )
        self.phones = 0

    def receipt(
        self, name: str = "Preferences.app", link: str = "Info.plist", **files: bytes
    ) -> dict[str, Any]:
        files = {
            "Info.plist": b"plist",
            "Preferences": b"code",
            "Assets.car": b"pictures",
            **files,
        }
        rows = [
            {"path": k, "sha256": hashlib.sha256(v).hexdigest()}
            for k, v in files.items()
        ]
        rows += [{"path": "Base.lproj"}, {"path": "Alias", "target": link}]
        return {"app_name": name, "executable": "Preferences", "entries": rows}

    def of(self, layer: dict[str, str] = LAYER, **change: Any) -> dict[str, Any]:
        args = SimpleNamespace(**{**vars(self.args), **change})
        out = runner.icon_set(args, {"daemon_indium_metal": layer}, self.receipt())
        assert out is not None
        return out

    def phone(self) -> tuple[Path, Path]:
        """a new device: its prefix and its home"""
        self.phones += 1
        prefix = self.base / f"launch/r/20261223T000000Z-{self.phones:04x}/p"
        home = prefix / "Users/runner"
        home.mkdir(parents=True)
        return prefix, home

    def draw(self, home: Path, *numbers: int, build: str = BUILD) -> Path:
        """what the icon service leaves in HOME after it drew the pictures NUMBERS"""
        folder = home / runner.ICON_FOLDER / FOLDER
        folder.mkdir(parents=True, exist_ok=True)
        for n in numbers:
            (folder / picture(n)).write_bytes(b"picture %d" % n)
        (folder / "store.index").write_bytes(
            b"index of %d" % len(list(folder.glob("*.isdata")))
        )
        (folder / "store-source-registry.map").write_bytes(b"map")
        (folder / "__cache_info__").write_bytes(
            plistlib.dumps({"ProductBuildVersion": build, "language": "en"})
        )
        return folder

    def keep(self, phone: tuple[Path, Path], icons: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = runner.icon_set_keep(*phone, self.root, icons, self.layer)
        self.assertEqual(
            [
                p.name
                for p in self.root.iterdir()
                if p.name.startswith(".") and p.is_dir()
            ],
            [],
            "no temporary folder stays",
        )
        return out

    def place(self, phone: tuple[Path, Path], icons: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = runner.icon_set_place(
            *phone, self.root, icons, self.layer
        )
        return out

    def look(
        self, record: dict[str, Any], phone: tuple[Path, Path], age: float
    ) -> bool:
        """the runner looks AGE seconds after the phone's launch"""
        record["icons"]["since"] = time.monotonic() - age
        return bool(runner.icons_look(self.args, record, *phone))

    def held(self, home: Path) -> set[str]:
        folder = home / runner.ICON_FOLDER / FOLDER
        return {p.name for p in folder.glob("*.isdata")}

    def test_the_second_phone_starts_with_what_the_first_drew(self) -> None:
        icons, first, second = self.of(), self.phone(), self.phone()
        self.assertEqual(self.place(first, icons)["why"], "no set yet")
        self.assertFalse((first[1] / runner.ICON_GROUP).exists())
        self.draw(first[1], 1, 2)
        self.assertEqual(self.keep(first, icons), {"kept": "yes"})
        self.assertEqual(self.place(second, icons)["placed"], 2)
        for p in (first[1] / runner.ICON_FOLDER / FOLDER).iterdir():
            copy = second[1] / runner.ICON_FOLDER / FOLDER / p.name
            self.assertEqual(copy.read_bytes(), p.read_bytes(), p.name)
        meta = plistlib.loads(
            (
                second[1]
                / runner.ICON_GROUP
                / ".com.apple.mobile_container_manager.metadata.plist"
            ).read_bytes()
        )
        self.assertEqual(meta["MCMMetadataIdentifier"], runner.ICON_GROUP.name)

    def test_a_new_home_of_ios_27_is_no_updated_one(self) -> None:
        """its container manager throws the pictures away in a home that no build noted itself in"""
        icons, first = self.of(), self.phone()
        self.assertEqual(self.place(first, icons)["placed"], 0)
        self.assertFalse((first[1] / runner.CONTAINER_NOTE).exists(), "no set yet")
        self.draw(first[1], 1)
        self.keep(first, icons)
        old = self.phone()
        self.assertEqual(self.place(old, icons)["placed"], 1)
        self.assertFalse((old[1] / "Library").exists(), "iOS 26.5 gets no note")
        version = {"ProductBuildVersion": BUILD, "ProductVersion": "27.2"}
        self.version.write_bytes(plistlib.dumps(version))
        new, used = self.phone(), self.phone()
        self.assertEqual(self.place(new, icons)["placed"], 1)
        note = plistlib.loads((new[1] / runner.CONTAINER_NOTE).read_bytes())
        self.assertEqual(note, {"LastBuildInfo": version})
        theirs = used[1] / runner.CONTAINER_NOTE
        theirs.parent.mkdir(parents=True)
        theirs.write_bytes(b"of another build")
        self.assertEqual(self.place(used, icons)["placed"], 1)
        self.assertEqual(theirs.read_bytes(), b"of another build")
        self.version.write_bytes(plistlib.dumps({"ProductBuildVersion": BUILD}))
        broken = self.phone()
        self.assertEqual(self.place(broken, icons)["placed"], 0, "and no error")

    def test_only_the_runtimes_own_app_takes_part(self) -> None:
        record = {"daemon_indium_metal": LAYER}
        self.assertIsNotNone(runner.icon_set(self.args, record, self.receipt()))
        for other in (
            self.receipt(Preferences=b"other code"),
            self.receipt(**{"Info.plist": b"other"}),
            self.receipt(**{"Assets.car": b"other pictures"}),
            self.receipt(More=b"a file more"),
            self.receipt(**{"Base.lproj/../Info.plist": b"plist"}),  # a second name
            self.receipt(link="../../elsewhere"),
            {
                **self.receipt(),
                "entries": [
                    *self.receipt()["entries"][:2],
                    {"path": "Assets.car"},
                    *self.receipt()["entries"][3:],
                ],
            },
            {**(own := self.receipt()), "entries": own["entries"][:-1]},
            self.receipt("Mine.app"),
            {"app_name": "Preferences.app", "executable": "Preferences", "entries": []},
            {},
        ):
            self.assertIsNone(runner.icon_set(self.args, record, other))
        for change in (
            {"icon_sets": None},
            {"xct": Path("x")},
            {"runtime_base_layer": None},
        ):
            args = SimpleNamespace(**{**vars(self.args), **change})
            self.assertIsNone(runner.icon_set(args, record, self.receipt()), change)
        self.assertIsNone(runner.icon_set(self.args, {}, self.receipt()))
        with mock.patch.dict(os.environ, {"FROSTLINE_ICON_SET": "0"}):
            self.assertIsNone(runner.icon_set(self.args, record, self.receipt()))

    def other_app(
        self, record: dict[str, Any], phone: tuple[Path, Path], receipt: Any
    ) -> None:
        runner.icons_other_app(record, phone[0], receipt, self.layer)

    def test_the_service_keeps_nothing_once_a_persons_app_comes(self) -> None:
        """it is stopped when idle and starts again within a phone: with the folder kept over that it showed the old icon of a changed app"""
        own = Path(runner.ICON_OWN_APPS)
        for receipt, stays in (
            (self.receipt(), True),
            (self.receipt(Preferences=b"a build with the runtime's name"), False),
            (self.receipt("Mine.app"), False),
            (None, False),
        ):
            phone, record = self.phone(), {"daemon_indium_metal": LAYER}
            runner.icons_start(self.args, record, self.receipt(), *phone)
            self.assertTrue((phone[0] / own).is_file())
            self.other_app(record, phone, receipt)
            self.assertEqual((phone[0] / own).exists(), stays, receipt)
            self.assertEqual("other_app" in record["icons"], not stays)
            self.other_app(record, phone, self.receipt())
            self.assertEqual((phone[0] / own).exists(), stays, "it never comes back")
        phone, record = self.phone(), {"daemon_indium_metal": LAYER}
        runner.icons_start(self.args, record, self.receipt("Mine.app"), *phone)
        self.other_app(record, phone, self.receipt())
        self.assertFalse((phone[0] / own).exists())
        self.assertNotIn("icons", record)

    def test_when_it_cannot_tell_the_service_keeps_nothing(self) -> None:
        own = Path(runner.ICON_OWN_APPS)
        for there in ("folder", "link", "file"):
            phone = self.phone()
            if there == "folder":
                (phone[0] / own / "x").mkdir(parents=True)
            elif there == "link":
                (phone[0] / own).symlink_to(self.app)
            else:
                (phone[0] / own).touch()
            self.other_app({}, phone, self.receipt("Mine.app"))
            self.assertFalse(os.path.lexists(phone[0] / own), there)
        self.assertTrue((self.app / "Info.plist").exists())

    def test_the_other_app_does_not_start_while_the_file_is_there(self) -> None:
        phone, record = self.phone(), {"daemon_indium_metal": LAYER}
        runner.icons_start(self.args, record, self.receipt(), *phone)
        with (
            mock.patch.object(runner, "guest_unlink", side_effect=OSError(30, "x")),
            mock.patch.object(runner, "guest_rmtree", side_effect=OSError(30, "x")),
            self.assertRaisesRegex(RuntimeError, "could not be removed"),
        ):
            self.other_app(record, phone, None)
        self.assertFalse(runner.icons_due(record, 1), "and the set is closed")

    def test_the_file_goes_before_anything_starts_the_other_app(self) -> None:
        """the two ways a running phone gets another app: in place (app_only_start) and with the next generation"""
        in_place = RUNNER[
            RUNNER.index("def app_only_start(") : RUNNER.index("def app_only_poll(")
        ]
        gone = in_place.index("        icons_other_app(record, prefix)")
        self.assertLess(in_place.index("app, rc_new = relaunch_app_verify("), gone)
        self.assertLess(gone, in_place.index("guest_write("))
        self.assertLess(gone, in_place.index("relaunch_kill_app("))
        change = RUNNER[
            RUNNER.index("# lab 2 C55: which app the next generation runs") :
        ]
        change = change[: change.index("cleared = bool(")]
        self.assertEqual(
            change.count("              dev_app = ")
            + change.count("dev_app, rc_new = "),
            2,
        )
        self.assertIn(
            "dev_exe = rc_new['executable']\n              icons_other_app(record, prefix, rc_new, args.runtime_base_layer)\n",
            change,
        )
        self.assertIn(
            "['CFBundleExecutable']\n              icons_other_app(record, prefix)\n",
            change,
        )

    def test_the_file_is_made_once_before_the_phones_first_app(self) -> None:
        self.assertEqual(
            RUNNER.count("/ ICON_OWN_APPS, "), 1, "only icons_start makes it"
        )
        start = RUNNER[
            RUNNER.index("def icons_start(") : RUNNER.index("def icons_other_app(")
        ]
        self.assertIn("/ ICON_OWN_APPS, ", start)

    def test_no_picture_of_a_persons_app_gets_into_the_set(self) -> None:
        """the runner looks only while the first app runs, and never again once another one came"""
        phone, record = self.phone(), {"daemon_indium_metal": LAYER}
        runner.icons_start(self.args, record, self.receipt(), *phone)
        self.assertTrue(runner.icons_due(record, 1))
        self.assertFalse(runner.icons_due(record, 2))
        self.other_app(record, phone, self.receipt("Preferences.app", Mine=b"x"))
        self.assertFalse(runner.icons_due(record, 1))
        loop = "if icons_due(record, generation) and icons_look(args, record, prefix, users):"
        self.assertEqual(RUNNER.count(loop), 1)
        self.assertEqual(RUNNER.count("icons_look(args"), 2, "the loop and its def")

    def test_a_phone_a_persons_tool_ran_in_gives_nothing(self) -> None:
        """`test xctest --headless --up` and `device spawn` run in a phone with Settings and may write in it: the runner looks for the folder
        that frostline_exec makes before a tool starts, after it has read the pictures"""
        icons, phone = self.of(), self.phone()
        self.draw(phone[1], 1, 2)
        tools = phone[0].parent / "exec"
        tools.mkdir()
        self.assertIn("tool", self.keep(phone, icons)["kept"])
        self.assertFalse((self.root / icons["set"]).exists())
        tools.rmdir()
        self.assertEqual(self.keep(phone, icons), {"kept": "yes"})
        made = (ROOT / "canon/stack/tools/frostline_exec.py").read_text()
        scratch = made[made.index("def exec_scratch(") :]
        self.assertIn("namespace = Path(prefix).parent", scratch)
        self.assertIn("base = namespace / 'exec'", scratch)
        keep = RUNNER[RUNNER.index("def icon_set_keep(") :]
        self.assertLess(keep.index("src.read("), keep.index("/ 'exec'"))

    def test_the_services_note_is_small_or_not_read(self) -> None:
        icons, phone = self.of(), self.phone()
        note = self.draw(phone[1], 1) / "__cache_info__"
        note.write_bytes(
            plistlib.dumps({"ProductBuildVersion": BUILD, "x": "x" * (1 << 17)})
        )
        self.assertEqual(
            self.keep(phone, icons), {"kept": "no: __cache_info__ is too large"}
        )

    def test_a_warm_phone_has_the_pictures_before_anything_runs_in_it(self) -> None:
        """the folder's manager answers nothing for a folder that comes into a running phone, and the icon service ended at that"""
        boot = RUNNER[RUNNER.index("standby_home = standby_home_start(args") :]
        start = "\n        icons_start(args, record, receipt, prefix, users) "
        self.assertLess(boot.index(start), boot.index("_generations(_gen_state)"))
        claim = RUNNER[RUNNER.index("dev_app, rc_claim = relaunch_app_verify(") :]
        claim = claim[: claim.index("standby_exchange_home(")]
        self.assertEqual(claim.count("icons_start("), 1)
        exchanged = "            if exchange:\n                record.pop('icons', None)\n                icons_start(args, record, rc_claim, prefix, standby_seed)\n"
        self.assertEqual(
            claim.count(exchanged), 1, "never into the home that the phone runs with"
        )
        gone = "icons_other_app(record, prefix, rc_claim, args.runtime_base_layer)"
        self.assertLess(claim.index(gone), claim.index(exchanged))
        self.assertEqual(RUNNER.count(start), 1, "every start: no condition")
        self.assertEqual(
            RUNNER.count("icons_start("), 3, "the claim, the start, the def"
        )

    def test_a_claim_keeps_the_phone_s_home_only_when_both_apps_are_alike(self) -> None:
        mine = self.receipt("Mine.app")
        rebuilt = self.receipt("Mine.app", Preferences=b"another build")
        copied = self.receipt(Preferences=b"a build with the runtime's name")
        for phone, claimed, fits in (
            (self.receipt(), self.receipt(), True),
            (self.receipt(), mine, False),
            (self.receipt(), copied, False),
            (mine, self.receipt(), False),
            (mine, mine, True),
            (mine, rebuilt, True),
        ):
            record: dict[str, Any] = {"daemon_indium_metal": LAYER}
            runner.icons_start(self.args, record, phone, *self.phone())
            self.assertEqual(
                runner.icons_claim(self.args, record, claimed, phone), fits, claimed
            )

    def test_a_launch_waits_a_second_at_most_for_another_phone(self) -> None:
        icons, phone = self.of(), self.phone()
        self.draw(phone[1], 1)
        self.assertEqual(self.keep(phone, icons), {"kept": "yes"})
        with open(self.root / ".lock", "a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            with mock.patch.object(runner, "ICON_LOCK_S", 0.2):
                t = time.monotonic()
                placed = self.place(self.phone(), icons)
                self.assertLess(time.monotonic() - t, 2)
            self.assertEqual(placed["placed"], 0)
            self.assertIn("BlockingIOError", placed["why"])
            self.assertIsNone(self.keep(phone, icons))
            record = {"icons": {**placed, "since": time.monotonic() - 5}}
            self.draw(phone[1], 1, 2)
            before = time.time() - 5
            for p in (phone[1] / runner.ICON_FOLDER / FOLDER).iterdir():
                os.utime(p, (before, before))
            runner.icons_look(self.args, record, *phone)
            self.assertNotIn("kept", record["icons"])
        runner.icons_look(self.args, record, *phone)
        self.assertEqual(record["icons"]["kept"], "yes", "again at the next look")
        self.assertEqual(self.place(self.phone(), icons)["placed"], 2)
        self.assertLessEqual(runner.ICON_LOCK_S, 2)

    def test_nothing_in_it_can_fail_a_launch(self) -> None:
        phone = self.phone()
        layer = {"daemon_indium_metal": LAYER}
        for args, record in (
            (SimpleNamespace(), {}),
            (SimpleNamespace(icon_sets=self.root), dict(layer)),
            (
                SimpleNamespace(**{**vars(self.args), "icon_sets": self.base / "x"}),
                layer,
            ),
        ):
            runner.icons_start(args, record, self.receipt(), *phone)
            if runner.icons_due(record, 1):
                self.look(record, phone, 60)
        folder = self.draw(phone[1], 1)
        os.utime(folder / picture(1), (100, 100))
        self.look({"icons": {"set": "x", "of": {}, "last": 0}}, phone, 5)
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), [".lock"])
        with mock.patch.object(runner, "icon_set", side_effect=RuntimeError("x")):
            record = {}
            runner.icons_start(self.args, record, self.receipt(), *phone)
        self.assertEqual(record, {"icons_error": "RuntimeError('x')"})

    def test_a_phone_is_looked_at_until_nothing_comes_any_more(self) -> None:
        phone, record = self.phone(), {"daemon_indium_metal": LAYER}
        runner.icons_start(self.args, record, self.receipt(), *phone)

        def look(age: float) -> bool:
            return self.look(record, phone, age)

        def paused(seconds: float, *numbers: int) -> None:
            for p in self.draw(phone[1], *numbers).iterdir():
                os.utime(p, (time.time() - seconds, time.time() - seconds))

        def kept() -> int:
            doc = runner.icon_set_doc(self.root / record["icons"]["set"])
            return sum(n.endswith(".isdata") for n in doc["files"]) if doc else 0

        self.assertFalse(look(9))  # nothing drawn yet
        paused(0, 1, 2)
        self.assertFalse(look(10))  # it draws
        paused(3, 1, 2)
        self.assertTrue(look(13))
        self.assertEqual(kept(), 2)
        self.assertTrue(runner.icons_due(record, 1), "a pause is not the end")
        self.assertFalse(look(14))
        paused(3, 1, 2, 3, 4)
        self.assertTrue(look(18))
        self.assertEqual(kept(), 4)
        paused(11, 1, 2, 3, 4)
        self.assertFalse(look(19))
        self.assertTrue(look(21))
        self.assertFalse(runner.icons_due(record, 1))

    def test_the_looks_end_on_a_phone_that_draws_nothing_or_without_end(self) -> None:
        for numbers in ((), (1,)):
            phone, record = self.phone(), {"daemon_indium_metal": LAYER}
            runner.icons_start(self.args, record, self.receipt(), *phone)
            if numbers:
                self.draw(phone[1], *numbers)
            self.look(record, phone, 59)
            self.assertTrue(runner.icons_due(record, 1))
            self.look(record, phone, 60)
            self.assertFalse(runner.icons_due(record, 1))

    def test_what_changes_a_picture_has_a_set_of_its_own(self) -> None:
        names = {
            icons["set"]
            for icons in (
                self.of(),
                self.of(runtime_base_layer_receipt="r2"),
                self.of(screen_scale=2),
                self.of(user_interface_style="dark"),
                self.of(device_language="de"),
                self.of(layer={**LAYER, "libFrostlineIndiumMetal.dylib": "bb"}),
            )
        }
        self.assertEqual(len(names), 6)
        self.assertEqual(self.of()["set"], self.of(user_interface_style="light")["set"])
        self.assertEqual(
            self.of()["set"], self.of(layer={**LAYER, "scope": "x"})["set"]
        )

    def test_a_set_only_grows(self) -> None:
        icons, first, more, other, same = (
            self.of(),
            self.phone(),
            self.phone(),
            self.phone(),
            self.phone(),
        )
        self.draw(first[1], 1, 2)
        self.keep(first, icons)
        self.place(more, icons)
        self.place(same, icons)
        self.draw(more[1], 3)
        self.assertEqual(self.keep(more, icons)["kept"], "yes")
        self.draw(other[1], 4, 5, 6)  # started before there was a set
        self.assertEqual(self.keep(other, icons)["kept"], "no: nothing new")
        self.assertEqual(self.keep(same, icons)["kept"], "no: nothing new")
        last = self.phone()
        self.place(last, icons)
        self.assertEqual(self.held(last[1]), {picture(n) for n in (1, 2, 3)})

    def test_a_set_the_service_threw_away_is_replaced(self) -> None:
        icons, first, refused, last = (
            self.of(),
            self.phone(),
            self.phone(),
            self.phone(),
        )
        self.draw(first[1], 1, 2, 3)
        self.keep(first, icons)
        record = self.place(refused, icons)
        for p in (refused[1] / runner.ICON_FOLDER / FOLDER).iterdir():
            p.unlink()
        self.assertTrue(self.keep(refused, record)["kept"].startswith("no: "))
        self.draw(refused[1], 7, 8)
        for p in (refused[1] / runner.ICON_FOLDER / FOLDER).iterdir():
            os.utime(p, (record["last"] + 1, record["last"] + 1))
        with mock.patch.object(runner.time, "time", lambda: record["last"] + 5):
            self.assertTrue(self.look({"icons": record}, refused, 9))
        self.assertEqual(record["kept"], "yes")
        self.place(last, icons)
        self.assertEqual(self.held(last[1]), {picture(7), picture(8)})

    def test_a_set_that_is_not_whole_is_thrown_away(self) -> None:
        def empty(cdir: Path) -> None:
            (cdir / picture(1)).write_bytes(b"")

        def gone(cdir: Path) -> None:
            (cdir / "store.index").unlink()

        def cut(cdir: Path) -> None:
            (cdir / "complete.json").write_text('{"folder": "')

        def nothing_said(cdir: Path) -> None:
            (cdir / "complete.json").unlink()

        def outside(cdir: Path) -> None:
            doc = json.loads((cdir / "complete.json").read_text())
            doc["files"]["../../x"] = "0"
            (cdir / "complete.json").write_text(json.dumps(doc))

        def another_file(
            cdir: Path,
        ) -> None:  # whole, by its digest, and no name of the service's
            doc = json.loads((cdir / "complete.json").read_text())
            (cdir / "other.plist").write_bytes(b"x")
            doc["files"]["other.plist"] = hashlib.sha256(b"x").hexdigest()
            (cdir / "complete.json").write_text(json.dumps(doc))

        def shut(cdir: Path) -> None:
            (cdir / picture(1)).chmod(0)

        icons = self.of()
        cdir = self.root / icons["set"]
        damages = (empty, gone, cut, nothing_said, outside, another_file, shut)
        for damage in damages:
            with self.subTest(damage.__name__):
                drawn, new = self.phone(), self.phone()
                self.draw(drawn[1], 1, 2)
                self.assertEqual(self.keep(drawn, icons)["kept"], "yes")
                damage(cdir)
                out = self.place(new, icons)
                self.assertEqual(out["placed"], 0, out)
                self.assertFalse((new[1] / runner.ICON_GROUP).exists())
                self.assertFalse(cdir.exists())

    def test_a_hostile_folder_gives_no_set(self) -> None:
        icons = self.of()
        secret = self.base / "secret"
        secret.write_bytes(b"an account file")

        def link(folder: Path) -> None:
            (folder / picture(9)).symlink_to(secret)

        def second_name(folder: Path) -> None:
            os.link(secret, folder / picture(9))

        def pipe(folder: Path) -> None:
            os.mkfifo(folder / picture(9))

        def other_build(folder: Path) -> None:
            self.draw(folder.parents[len(runner.ICON_FOLDER.parts)], build="98Z9")

        def no_index(folder: Path) -> None:
            (folder / "store.index").unlink()

        def large(folder: Path) -> None:
            os.truncate(folder / picture(1), runner.ICON_BYTES_MAX + 1)

        def many(folder: Path) -> None:
            for n in range(100, 100 + runner.ICON_FILES_MAX):
                (folder / picture(n)).touch()

        def two_folders(folder: Path) -> None:
            (folder.parent / FOLDER.replace("AAC9190B", "BBC9190B")).mkdir()

        for harm in (
            link,
            second_name,
            pipe,
            other_build,
            no_index,
            large,
            many,
            two_folders,
        ):
            with self.subTest(harm.__name__):
                phone = self.phone()
                harm(self.draw(phone[1], 1, 2))
                out = self.keep(phone, icons)
                self.assertTrue(out["kept"].startswith("no: "), out)
                self.assertFalse((self.root / icons["set"]).exists())
        self.assertEqual(self.keep(self.phone(), icons)["kept"][:4], "no: ")

    def test_only_the_services_own_files_are_taken(self) -> None:
        icons, phone, new = self.of(), self.phone(), self.phone()
        folder = self.draw(phone[1], 1)
        (folder / "extra").write_bytes(b"x")
        (folder / "__METAL_CACHE__").mkdir()
        self.assertEqual(self.keep(phone, icons)["kept"], "yes")
        self.place(new, icons)
        placed = {p.name for p in (new[1] / runner.ICON_FOLDER / FOLDER).iterdir()}
        self.assertEqual(
            placed,
            {picture(1), "store.index", "store-source-registry.map", "__cache_info__"},
        )

    def test_phones_that_end_and_start_together_see_whole_sets(self) -> None:
        icons, bad = self.of(), []

        def life(me: int) -> None:
            for turn in range(12):
                phone = phones[me][turn]
                out = self.place(phone, icons)
                if "not whole" in out.get("why", "") or out.get("why", "").startswith(
                    "OSError"
                ):
                    bad.append(out)
                have = self.held(phone[1])
                if len(have) != out["placed"]:
                    bad.append((out, have))
                self.draw(phone[1], me * 100 + turn)
                runner.icon_set_keep(*phone, self.root, icons, self.layer)

        phones = [[self.phone() for _ in range(12)] for _ in range(6)]
        threads = [threading.Thread(target=life, args=(i,)) for i in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)
        self.assertEqual(bad, [])
        last = self.phone()
        self.assertGreater(self.place(last, icons)["placed"], 11)

    def test_a_full_device_gets_none_and_starts(self) -> None:
        icons, phone, new = self.of(), self.phone(), self.phone()
        self.draw(phone[1], 1, 2)
        self.keep(phone, icons)
        real, calls = runner.guest_write, []

        def full(*args: Any, **how: Any) -> Any:
            calls.append(args)
            if len(calls) == 3:
                raise OSError(28, "No space left on device")
            return real(*args, **how)

        with mock.patch.object(runner, "guest_write", full):
            out = self.place(new, icons)
        self.assertEqual(out["placed"], 0)
        self.assertFalse((new[1] / runner.ICON_GROUP).exists(), "nothing half placed")
        self.assertTrue((self.root / icons["set"]).exists(), "the set was not at fault")

    def test_a_mended_layer_takes_the_place_of_the_old_ones_sets(self) -> None:
        def drawn(icons: dict[str, Any], n: int) -> Path:
            phone = self.phone()
            self.draw(phone[1], n)
            self.assertEqual(self.keep(phone, icons)["kept"], "yes")
            return self.root / icons["set"]

        dark = drawn(self.of(user_interface_style="dark"), 1)
        runtime = drawn(self.of(runtime_base_layer_receipt="r3"), 3)
        half = self.root / ".half.1"  # a save killed before its rename
        half.mkdir()
        (half / "complete.json").write_bytes((dark / "complete.json").read_bytes())
        light = drawn(self.of(), 4)
        self.assertEqual(
            {p for p in self.root.iterdir() if p.is_dir()}, {dark, runtime, light}
        )
        mended = drawn(
            self.of(layer={**LAYER, "libFrostlineIndiumMetal.dylib": "bb"}), 5
        )
        self.assertEqual(
            {p for p in self.root.iterdir() if p.is_dir()}, {runtime, mended}
        )


if __name__ == "__main__":
    unittest.main()
