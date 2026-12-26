"""A fork, and a device that starts again, run the very build their device ran: the copy its launch made, whatever is filed under the
app's name by now (every Flutter app is a Runner.app).

Run: cd canon/stack/tools && python3 -m unittest tests.test_own_copy"""

import argparse
import fcntl
import os
import plistlib
import shutil
import sys
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

from _scratch import scratch_dir

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-own-"))
sys.argv = ["frostline"]
import frostline_appstage  # noqa: E402
import frostline_core as F  # noqa: E402
from frostline_commands import lifecycle, up_effects  # noqa: E402
from test_runtime_protocol import ask  # noqa: E402

MINE, OTHER = "com.example.mine", "com.example.other"


class OwnCopy(unittest.TestCase):
    def setUp(self) -> None:
        self.state = Path(scratch_dir(self.addCleanup))
        self.app = self.state / "apps" / "Runner.app"
        self.copies = self.state / "frostline-apps"
        self.app.parent.mkdir(mode=0o700)
        self.copies.mkdir()
        for name, value in {
            "CFG": SimpleNamespace(state=self.state),
            "APPS": self.copies,
            "DEVICE": "d1",
            "_verdict_helper": lambda: None,
            "live_sessions": list,
        }.items():
            self.enterContext(patch.object(F, name, value))
        self.enterContext(
            patch.object(F.FC, "protected_dir", lambda *_: self.state / "none")
        )
        self.addCleanup(self.let_go)
        for name, nothing in (("FILED_BUILD", ""), ("OWN_COPY", None)):
            self.enterContext(patch.object(F.H, name, nothing))

    def let_go(self) -> None:
        """what the end of a launch step does (its copies are held until then)"""
        for fd in F._HELD.values():
            os.close(fd)
        F._HELD.clear()

    def file(self, bundle_id: str, body: str = "") -> None:
        shutil.rmtree(self.app, ignore_errors=True)
        self.app.mkdir()
        plist = {"CFBundleIdentifier": bundle_id, "CFBundleExecutable": "Runner"}
        (self.app / "Info.plist").write_bytes(plistlib.dumps(plist))
        (self.app / "Runner").write_text(body or bundle_id)

    def body(self, copy: Path) -> str:
        return (copy / "expanded" / "Runner.app" / "Runner").read_text()

    def refused(self, stage: Callable[[Path], object] = F.stage_app) -> F.Fail:
        before = sorted(p.name for p in self.copies.iterdir())
        with self.assertRaises(F.Fail) as caught:
            stage(self.app)
        self.assertEqual(sorted(p.name for p in self.copies.iterdir()), before)
        return caught.exception

    def test_the_copy_is_taken_as_it_is_whatever_has_the_name(self) -> None:
        self.file(MINE)
        copy, digest, receipt = F.stage_app(self.app)
        F.H.OWN_COPY = str(copy), digest
        self.file(OTHER)
        with patch.object(shutil, "copytree", side_effect=AssertionError("copied")):
            self.assertEqual(F.stage_app(self.app), (copy, digest, receipt))
            shutil.rmtree(self.app)
            self.assertEqual(F.stage_app(self.app), (copy, digest, receipt))
        self.assertEqual(self.body(copy), MINE)

    def test_a_copy_that_is_gone_or_another_is_refused(self) -> None:
        self.file(MINE)
        copy, digest, _ = F.stage_app(self.app)
        elsewhere = self.state / copy.name
        shutil.copytree(copy, elsewhere)
        link = self.copies / "link-0123456789ab"
        link.symlink_to(copy)
        for what, own in {
            "gone": (str(copy) + "0", digest),
            "another": (str(copy), "0" * 64),
            "of another place": (str(elsewhere), digest),
            "a link": (str(link), digest),
        }.items():
            for stage in (F.stage_app, F.stage_live):
                with self.subTest(what=what, stage=stage.__name__):
                    F.H.OWN_COPY = own
                    said = self.refused(stage)
                    self.assertEqual(said.kind, "not-found")
                    self.assertIn("nothing was started", str(said))

    def test_a_live_slot_is_copied_for_another_device(self) -> None:
        """a --dev device's copy is its own slot, which its next `relaunch --app` swaps: a fork of it gets one of its own"""
        self.file(MINE)
        slot, digest, *_ = F.stage_live(self.app)
        self.file(OTHER)
        F.H.OWN_COPY = str(slot), digest
        with patch.object(F, "DEVICE", "d2"):
            copy, _, receipt = F.stage_app(self.app)
        self.assertNotEqual(copy, slot)
        self.assertEqual((self.body(copy), receipt["app"]), (MINE, str(self.app)))
        # and the device itself, when it starts again, goes on in the slot
        kept = os.stat(slot)
        self.assertEqual(F.stage_live(self.app)[:2], (slot, digest))
        self.assertEqual(os.stat(slot), kept)

    def test_a_slot_that_is_swapped_during_the_copy_starts_nothing(self) -> None:
        self.file(MINE)
        slot, digest, *_ = F.stage_live(self.app)
        F.H.OWN_COPY = str(slot), digest
        copy2, old = shutil.copy2, self.state / "old"

        def swapping(src: str, dst: str) -> str:
            copy2(src, dst)
            if not old.exists():  # after the first file, as a `relaunch --app` would
                os.rename(slot, old)
                shutil.copytree(old, slot, copy_function=copy2)
            return dst

        with (
            patch.object(F, "DEVICE", "d2"),
            patch.object(shutil, "copy2", swapping),
        ):
            said = self.refused()
        self.assertEqual(said.kind, "busy")
        self.assertIn("another build while its app was copied", str(said))

    def test_two_launches_can_copy_one_slot_at_once(self) -> None:
        self.file(MINE)
        slot, digest, *_ = F.stage_live(self.app)
        F.H.OWN_COPY = str(slot), digest
        copy2 = shutil.copy2
        others: list[bool] = []
        time.sleep(0.02)  # the mark is in another tick of the file system's clock

        def beside(src: str, dst: str) -> str:
            if not others:  # the second fork of that device is given it now
                others.append(F._hold_copy(slot, digest))
            copy2(src, dst)
            return dst

        with patch.object(F, "DEVICE", "d2"), patch.object(shutil, "copy2", beside):
            d = F.stage_app(self.app)[0]
        self.assertEqual(others, [True])
        self.assertNotEqual(Path(d), slot)

    def test_a_slot_that_is_swapped_once_its_receipt_was_read_starts_nothing(
        self,
    ) -> None:
        self.file(MINE)
        slot, digest, *_ = F.stage_live(self.app)
        F.H.OWN_COPY = str(slot), digest
        self.file(MINE, "a newer build")
        read = frostline_appstage.own_copy

        def then_swapped(*args: Any) -> tuple[Path, dict[str, Any]]:  # noqa: ANN401
            got = read(*args)
            with patch.object(F.H, "OWN_COPY", None):  # `relaunch --app`
                self.assertEqual(F.stage_live(self.app)[0], slot)
            return got

        with (
            patch.object(frostline_appstage, "own_copy", then_swapped),
            self.assertRaises(F.Fail) as said,
            patch.object(F, "live_slot", lambda _: slot),
            patch.object(F, "DEVICE", "d2"),
        ):
            F.stage_app(self.app)
        self.assertEqual(said.exception.kind, "busy")
        self.assertEqual([p for p in self.copies.iterdir() if p.is_dir()], [slot])

    def test_what_a_phone_runs_is_asked_by_its_own_build(self) -> None:
        """`up` of an app that runs already: under its name another one may lie by now"""
        self.file(MINE)
        copy, digest, _ = F.stage_app(self.app)
        self.file(OTHER)
        session = {"id": "s", "state": "ready", "app": {"bundle_id": MINE}}
        host = MagicMock(H=F.H, Fail=F.Fail, DEVICE="d1")
        host.read_session.return_value = session
        host._holder.return_value = {"app": "Mine"}
        host._resolve_caller_app.return_value = str(self.app)
        a = argparse.Namespace(target=str(self.app))
        F.H.OWN_COPY = str(copy), digest
        said = up_effects.running_app_reply(a, host)
        self.assertTrue(said and said["already"])
        F.H.OWN_COPY = None
        with self.assertRaises(F.Fail):
            up_effects.running_app_reply(a, host)

    def test_the_cleanup_leaves_a_copy_that_is_held(self) -> None:
        made = []
        for n in range(4):
            self.file(MINE, f"build {n}")
            made.append(F.stage_app(self.app)[0])
            os.utime(made[-1], (1000 + n, 1000 + n))
        self.let_go()
        fd = os.open(made[0], os.O_RDONLY | os.O_DIRECTORY)
        fcntl.flock(fd, fcntl.LOCK_SH)  # as appstore.HoldCopy
        out = F.prune_staged(MINE)
        self.assertEqual((out["staged_removed"], out["errors"]), (1, 0))
        self.assertEqual([p.exists() for p in made], [True, False, True, True])
        os.close(fd)
        self.assertEqual(F.prune_staged(MINE)["staged_removed"], 1)
        self.assertEqual([p.exists() for p in made], [False, False, True, True])

    def test_options_saved_for_the_name_count_only_for_the_same_app(self) -> None:
        self.file(MINE)
        copy, digest, _ = F.stage_app(self.app)
        host: Any = SimpleNamespace(H=F.H)
        self.assertTrue(up_effects._names_the_app(str(self.app), host))
        F.H.OWN_COPY = str(copy), digest
        self.file(MINE, "a newer build")
        self.assertTrue(up_effects._names_the_app(str(self.app), host))
        self.file(OTHER)
        self.assertFalse(up_effects._names_the_app(str(self.app), host))
        shutil.rmtree(self.app)
        self.assertFalse(up_effects._names_the_app(str(self.app), host))
        F.H.OWN_COPY = None  # `up NAME`: whatever is filed there
        self.assertTrue(up_effects._names_the_app(str(self.app), host))

    def test_the_request_names_the_app_and_its_copy(self) -> None:
        """the launch goes by the registry's path though nothing lies there, and reads the copy"""
        self.file(MINE)
        copy, digest, _ = F.stage_app(self.app)
        shutil.rmtree(self.app)
        spec = {
            "words": ["Runner"],
            "app_path": str(self.app),
            "app_copy": str(copy),
            "app_receipt": digest,
        }

        def step(a: argparse.Namespace, host: MagicMock) -> dict[str, Any]:
            asked = lifecycle._launch_args(host, "up", a)
            self.assertEqual((asked.target, asked.app), (str(self.app), None))
            self.assertEqual(F._resolve_caller_app(asked, asked.target), str(self.app))
            asked.app = asked.target
            self.assertEqual(up_effects._filed(asked), copy / "expanded" / "Runner.app")
            return {"reply": {"ok": True}}

        with patch.object(lifecycle, "up_step", step):
            self.assertTrue(ask("up", "boot.launch", spec, H=F.H, CFG=F.CFG)[0])
        for what, bad in {
            "no receipt": {k: v for k, v in spec.items() if k != "app_receipt"},
            "no copy": {k: v for k, v in spec.items() if k != "app_copy"},
            "no name": {k: v for k, v in spec.items() if k != "app_path"},
            "and a filed build": {**spec, "app_build": "1-1"},
            "a number": {**spec, "app_copy": 1},
        }.items():
            with self.subTest(what=what), self.assertRaises(F.Fail):
                ask("up", "boot.launch", bad, H=F.H, CFG=F.CFG)
        with self.assertRaises(F.Fail):
            ask("relaunch", "boot.relaunch", spec, H=F.H, CFG=F.CFG)


if __name__ == "__main__":
    unittest.main()
