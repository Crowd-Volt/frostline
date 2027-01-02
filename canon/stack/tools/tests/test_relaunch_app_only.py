"""`relaunch` replaces the app's process alone when that gives the same result, restarts the device's services when it must, and
says which it did and why. The relaunch runs as in test_relaunch_interrupted; the test plays the runner and DisplayHost."""

import argparse
import hashlib
import json
import os
import plistlib
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault(
    "FROSTLINE_HOME", str(Path(__file__).resolve().parents[2])
)  # frostline_core asks for a kit when it loads
import frostline_core as core  # noqa: E402
import session_store_fake as SSF  # noqa: E402
import test_relaunch_interrupted as TRI  # noqa: E402
from frostline_commands import app_only, lifecycle  # noqa: E402
from frostline_commands.host import Host  # noqa: E402

OLD, NEW = 4242, 5555


def macho(entitlements: bytes, code: bytes = b"") -> bytes:
    """an arm64 Mach-O file with one __TEXT,__entitlements section, and code after it"""
    at = 32 + 72 + 80
    section = struct.pack(
        "<16s16sQQIIIIIIII",
        b"__entitlements",
        b"__TEXT",
        0,
        len(entitlements),
        at,
        0,
        0,
        0,
        0,
        0,
        0,
        0,
    )
    segment = struct.pack(
        "<II16sQQQQiiII", 0x19, 72 + 80, b"__TEXT", 0, 0, 0, 0, 0, 0, 1, 0
    )
    head = struct.pack(
        "<IiiIIIII", 0xFEEDFACF, 0x0100000C, 0, 2, 1, len(segment) + len(section), 0, 0
    )
    return head + segment + section + entitlements + code


def build(
    root: Path, *, bundle: str = "a.b", rights: bytes = b"one", code: bytes = b""
) -> Path:
    app = root / "Hello.app"
    (app / "PlugIns" / "W.appex").mkdir(parents=True)
    info = {"CFBundleIdentifier": bundle, "CFBundleExecutable": "Hello"}
    (app / "Info.plist").write_bytes(plistlib.dumps(info))
    (app / "Hello").write_bytes(macho(rights, code))
    (app / "PlugIns" / "W.appex" / "W").write_bytes(b"widget")
    return app


def put(slot: Path, app: Path, receipt: str) -> dict:
    """stages APP in SLOT as `up` and `relaunch --app` do; the session's word on it"""
    shutil.rmtree(slot, ignore_errors=True)
    shutil.copytree(app, slot / "expanded" / app.name)
    (slot / "receipt.json").write_text(receipt)
    digest = hashlib.sha256(receipt.encode()).hexdigest()
    return {"dir": str(slot), "app_name": app.name, "receipt_sha256": digest}


def state_root(test: unittest.TestCase, root: Path) -> None:
    """ROOT is the state folder, below which the device's own files are read"""
    named = mock.patch.dict(os.environ, FROSTLINE_STATE=str(root))
    named.start()
    test.addCleanup(named.stop)


class WhatNeedsTheDevice(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)
        state_root(self, self.d)
        (self.d / "frames").mkdir()
        (self.d / "frames" / app_only.READY).write_text(
            json.dumps({"provider_pid": os.getpid()})
        )
        self.session: dict = {"app": put(self.d / "slot", build(self.d / "was"), "one")}
        self.held = None
        self.upright = 1  # the orientation an app stands in on this phone held upright
        self.host = SimpleNamespace(
            _device_host=lambda s: True,
            interface_for=lambda s, device: self.upright,
            _frame_cli=lambda: None,
            FRAME=SimpleNamespace(frame_step_hold=lambda cli, s: self.held),
        )

    def why(
        self,
        app: Path | None = None,
        *,
        old: int | None = OLD,
        clear_state: bool = False,
    ) -> str | None:
        words = argparse.Namespace(clear_state=clear_state)
        host = cast(Host, self.host)
        why = app_only.why_not(host, self.session, words, self.d / "frames", old)
        return (
            why
            if why or not app
            else app_only.changed(app_only.running(self.session), app_only.setup(app))
        )

    def test_new_code_and_the_same_build_need_the_app_alone(self) -> None:
        self.assertIsNone(self.why())
        self.assertIsNone(self.why(build(self.d / "new", code=b"new code")))

    def test_what_the_services_were_set_up_from_needs_the_device(self) -> None:
        widget = build(self.d / "widget")
        (widget / "PlugIns" / "W.appex" / "W").write_bytes(b"new widget")
        info = build(self.d / "info")
        (info / "Info.plist").write_bytes((info / "Info.plist").read_bytes() + b"\n")
        broken = build(self.d / "broken")
        (broken / "Hello").write_bytes(b"not a program")
        for app, said in (
            (build(self.d / "id", bundle="a.c"), "another bundle id (a.b -> a.c)"),
            (build(self.d / "rights", rights=b"two"), "the entitlements changed"),
            (widget, "an app extension changed"),
            (info, "Info.plist or a translation of it changed"),
            (broken, "the build could not be read"),
        ):
            with self.subTest(said):
                self.assertIn(said, self.why(app) or "")

    def test_a_translation_of_info_plist_counts_and_other_translations_do_not(
        self,
    ) -> None:
        was = build(self.d / "translated")
        (was / "de.lproj").mkdir()
        (was / "de.lproj" / "InfoPlist.strings").write_bytes(b"camera: old text")
        self.assertIsNone(app_only.changed(app_only.setup(was), app_only.setup(was)))
        for name, text, counts in (
            ("de.lproj/InfoPlist.strings", b"camera: new text", True),
            ("fr.lproj/InfoPlist.strings", b"camera: a new language", True),
            ("InfoPlist.loctable", b"camera: all languages", True),
            ("de.lproj/Localizable.strings", b"a button", False),
        ):
            with self.subTest(name):
                new = Path(shutil.copytree(was, self.d / name.replace("/", "-")))
                (new / name).parent.mkdir(exist_ok=True)
                (new / name).write_bytes(text)
                said = app_only.changed(app_only.setup(was), app_only.setup(new))
                self.assertEqual(
                    said,
                    "Info.plist or a translation of it changed" if counts else None,
                )

    def test_a_relaunch_that_was_stopped_after_its_build_was_staged(self) -> None:
        """the folder holds another build then than the services were started from"""
        info = build(self.d / "info")
        (info / "Info.plist").write_bytes((info / "Info.plist").read_bytes() + b"\n")
        first = app_only.running(self.session)
        now = put(self.d / "slot", info, "two")
        new = app_only.staged(now["dir"], now["app_name"])
        self.assertIn(
            "was stopped",
            app_only.changed(app_only.running(self.session), new) or "",
        )
        self.session[app_only.SESSION_FIELD] = (
            first  # what a relaunch writes down first
        )
        self.assertEqual(
            app_only.changed(app_only.running(self.session), new),
            "Info.plist or a translation of it changed",
        )

    def test_an_app_that_is_not_in_front_needs_the_device(self) -> None:
        for text, needs in (("0 77\n", True), ("1 78\n", False)):
            (self.d / "frames" / "scene-foreground").write_text(text)
            self.assertEqual("lock screen" in (self.why() or ""), needs, text)

    def test_a_system_prompt_needs_the_device(self) -> None:
        for text, needs in (
            ('{"state": "visible", "title": "Contacts"}', True),
            ('{"state": "answered", "answer": 1}', False),
            ('{"state": "cancelled"}', False),
            ("{", True),
        ):
            (self.d / "frames" / "frostline-system-alert.json").write_text(text)
            self.assertEqual("system prompt" in (self.why() or ""), needs, text)

    def test_regions_set_on_the_device_need_it(self) -> None:
        (self.d / "frames" / "scene-regions").write_text("division:0,400,402,30\n")
        self.assertIn("regions", self.why() or "")

    def test_a_clock_that_is_held_needs_the_device(self) -> None:
        self.held = {"id": "frz1", "state": "frozen", "step": 0}
        self.assertIn("frozen", self.why() or "")

    def test_a_changed_permission_needs_the_device(self) -> None:
        (self.d / "frames" / "privacy-status").write_text(
            "seq=1 outcome=done service=-\n"
        )
        self.assertIn("permission", self.why() or "")

    def test_a_turned_screen_needs_the_device(self) -> None:
        for name, text, needs in (
            ("scene-orientation", "1\n", False),
            ("scene-orientation", "3\n", True),
            ("scene-orientation", "1\n", False),
            ("device-orientation", "1\n", True),  # turned and turned back: not trusted
        ):
            (self.d / "frames" / name).write_text(text)
            self.assertEqual("turned" in (self.why() or ""), needs, (name, text))

    def test_the_inner_screen_of_a_phone_that_folds_is_not_a_turned_one(self) -> None:
        self.upright = 4
        for text, needs in (("4\n", False), ("1\n", False), ("3\n", True)):
            (self.d / "frames" / "scene-orientation").write_text(text)
            self.assertEqual("turned" in (self.why() or ""), needs, text)

    def test_a_nearly_full_input_log_is_emptied(self) -> None:
        for n, needs in ((3, False), (49152, False), (49153, True)):
            (self.d / "frames" / f"frostline-plan-result-{n}.json").write_text("{}")
            self.assertEqual("inputs" in (self.why() or ""), needs, n)

    def test_a_device_or_a_call_that_cannot_keep_the_services(self) -> None:
        self.assertIn("--clear-state", self.why(clear_state=True) or "")
        self.assertIn("not running", self.why(old=None) or "")
        self.host._device_host = lambda s: False
        self.assertIn("device host", self.why() or "")
        self.host._device_host = lambda s: True
        (self.d / "frames" / app_only.READY).unlink()
        self.assertIn("cannot replace", self.why() or "")


class TheOldPictureIsNotTheNewApps(unittest.TestCase):
    """after the swap the old app's picture stays until the new app draws, also once the new app has its context"""

    def test_only_a_frame_drawn_after_the_swap_counts(self) -> None:
        size = core.SCREEN_W * core.SCREEN_H
        old, new = (
            bytes([shade, 0, 0, 255]) * (size - 1) + b"\1\2\3\4" for shade in (10, 20)
        )
        now = {"context": 1, "count": 7, "screen": old}
        with (
            mock.patch.object(core, "frames", lambda s: Path("/nonexistent")),
            mock.patch.object(core, "context_id", lambda fr: now["context"]),
            mock.patch.object(core, "present_count", lambda s: now["count"]),
            mock.patch.object(core, "frame_bytes", lambda s, **k: now["screen"]),
            mock.patch.object(
                core, "screen_size", lambda s, raw=None: (core.SCREEN_W, core.SCREEN_H)
            ),
            mock.patch.object(core.ReadyWatch, "_find", lambda watch: None),
        ):
            watch = core.ReadyWatch({}, from_end=True, previous_context=1)
            watch.app_replaced(1)
            watch.poll()
            now["context"] = 2
            watch.poll()
            self.assertIsNone(watch.first_ui)
            now.update(count=8, screen=new)
            watch.poll()
        self.assertIsNotNone(watch.first_ui)
        self.assertEqual(
            watch.deferred_launch_body, new[core.STATUS_ROWS * core.SCREEN_W * 4 :]
        )


class TheOldAppsLogIsNotTheNewApps(unittest.TestCase):
    """the old app writes in the same log until it is gone, and DisplayHost's own line about the swap comes after that"""

    READY = b"frostline-milestone name=ui-ready content=content mono_us=1\n"
    SWAP = b"linux-display app-only cycle=2 old=10 new=11 exit-code=9 replace_us=9\n"

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)
        state_root(self, self.d)
        self.log = self.d / "stderr.log"
        self.log.write_bytes(b"old lines\n")
        size = core.SCREEN_W * core.SCREEN_H
        screen = bytes([10, 0, 0, 255]) * (size - 1) + b"\1\2\3\4"
        self.context = 1
        for name, to in {
            "frames": lambda s: self.d,
            "context_id": lambda fr: self.context,
            "present_count": lambda s: 7,
            "frame_bytes": lambda s, **k: screen,
            "screen_size": lambda s, raw=None: (core.SCREEN_W, core.SCREEN_H),
        }.items():
            fake = mock.patch.object(core, name, to)
            fake.start()
            self.addCleanup(fake.stop)
        self.watch = core.ReadyWatch(
            {"app_run": str(self.d)}, grace=30.0, from_end=True, previous_context=1
        )
        self.watch._find()

    def add(self, *lines: bytes) -> None:
        with self.log.open("ab") as f:
            f.write(b"".join(lines))

    def test_ready_is_read_from_behind_the_swap(self) -> None:
        self.add(self.READY, self.SWAP)
        self.watch.app_replaced(2)
        self.watch.poll()
        self.assertIsNone(self.watch.ready())
        self.add(self.READY)
        self.watch.poll()
        self.assertIsNotNone(self.watch.ready())

    def test_a_ready_that_came_before_the_answer_was_read_counts(self) -> None:
        self.add(self.READY, self.SWAP, self.READY)
        self.watch.app_replaced(2)
        self.watch.poll()
        self.assertIsNotNone(self.watch.ready())

    def test_without_the_line_nothing_older_counts(self) -> None:
        self.add(self.READY)
        self.watch.app_replaced(2)
        self.watch.poll()
        self.assertIsNone(self.watch.ready())

    def test_the_first_ui_of_a_still_screen(self) -> None:
        """its only frame was drawn before the display's count was read, and no other one comes"""
        self.add(self.SWAP)
        self.watch.app_replaced(2)
        self.context = 2
        self.watch.poll_first()
        self.assertIsNone(self.watch.first_ui)
        self.add(self.READY)
        self.watch.poll_first()
        self.assertIsNotNone(self.watch.first_ui)


class RelaunchReplacesTheApp(TRI.RelaunchCase):
    def setUp(self) -> None:
        super().setUp()
        (self.d / "prefix" / "device").mkdir(parents=True)
        (self.d / "prefix" / "device" / "host.present").write_text("")
        SSF.put(self.d, dict(self.record(), prefix=str(self.d / "prefix")))
        self.frames = self.d / "app" / "frames"
        self.frames.mkdir(parents=True, exist_ok=True)
        (self.frames / app_only.READY).write_text(
            json.dumps({"provider_pid": os.getpid()})
        )

    def taken(self, child: subprocess.Popen[str]) -> dict:
        self.wait_for(child, lambda: self.request() is not None, "no request written")
        req = self.request()
        assert req is not None
        body = json.loads(req.read_text())
        os.rename(req, req.with_suffix(".taken"))
        return body

    def replace(self) -> None:
        (self.d / "app-pid").write_text(str(NEW))
        (self.frames / app_only.DONE).write_text(
            json.dumps({"cycle": 1, "old": OLD, "new": NEW, "replace_us": 9})
        )

    def last(self) -> tuple:
        rec = self.record()["relaunches"][-1]
        return rec["replaced"], rec["why"], rec["generation"], rec["pid"]

    def test_the_app_alone_is_replaced_and_the_input_plan_goes_on(self) -> None:
        child = self.start()
        body = self.taken(child)
        self.assertEqual(
            (body["app_only"], body["generation"], body["from_pid"]), (True, 1, OLD)
        )
        self.replace()
        (self.d / "home").write_text("")
        out, err = child.communicate(timeout=30)
        self.assertEqual(child.returncode, 0, (out, err))
        self.assertEqual(
            self.last(),
            (
                "app",
                "nothing the device's services were set up from has changed",
                1,
                NEW,
            ),
        )
        self.assertEqual((self.d / "counter-plan").read_text(), "7")
        self.assertFalse((self.d / "counter-text").exists())

    def test_an_app_with_arguments_of_its_own_never_lends_them(self) -> None:
        """the display host starts an app replaced alone with the arguments of the one before"""
        host = mock.Mock(_device_host=lambda _: True)
        for session, words in (({}, ["-a", "1"]), ({"start_arguments": True}, [])):
            why = app_only.why_not(
                host,
                session,
                argparse.Namespace(clear_state=False, app_arguments=words),
                self.frames,
                OLD,
            )
            self.assertIn("arguments", why or "")

    def test_a_device_that_restarts_after_all_is_followed(self) -> None:
        child = self.start()
        self.taken(child)
        (self.d / "app" / "frames.g1").mkdir()
        (self.d / "gen").write_text("2")
        (self.d / "app-pid").write_text(str(NEW))
        (self.d / "home").write_text("")
        out, err = child.communicate(timeout=30)
        self.assertEqual(child.returncode, 0, (out, err))
        self.assertEqual(
            self.last(),
            ("services", "the device could not replace its app alone", 2, NEW),
        )
        self.assertFalse((self.d / "counter-plan").exists())

    def test_a_device_that_restarts_after_the_swap_is_followed(self) -> None:
        """the new app died before the runner had read DisplayHost's word: it starts the whole device again"""
        child = self.start()
        self.taken(child)
        self.replace()
        self.wait_for(
            child,
            lambda: not (self.d / "counter-text").exists(),
            "the new app was not seen",
        )
        (self.d / "app-pid").write_text("0")
        (self.d / "app" / "frames.g1").mkdir()
        (self.d / "gen").write_text("2")
        (self.d / "app-pid").write_text(str(NEW + 1))
        time.sleep(0.5)
        (self.d / "home").write_text("")
        out, err = child.communicate(timeout=30)
        self.assertEqual(child.returncode, 0, (out, err))
        self.assertEqual(self.last()[:3], ("services", lifecycle.NOT_ALONE, 2))
        self.assertFalse((self.d / "counter-plan").exists())

    def test_what_happens_while_the_build_is_staged_counts(self) -> None:
        stage = "F._relaunch_stage = lambda s, a, **k: None\n"
        self.assertIn(stage, TRI.CHILD)
        turned = stage.replace(
            "None\n", "(frames / 'device-orientation').write_text('3\\n') and None\n"
        )
        with mock.patch.object(TRI, "CHILD", TRI.CHILD.replace(stage, turned)):
            child = self.start("--app", str(build(self.d / "new")))
            body = self.taken(child)
        self.assertNotIn("app_only", body)
        child.kill()
        child.communicate()

    def test_the_first_ui_hands_over_the_new_apps_context(self) -> None:
        """an input sent with the old app's says ok and is lost"""
        SSF.put(self.d, dict(self.record(), context=11))
        child = self.start("--until", "first-ui")
        self.taken(child)
        self.replace()
        (self.d / "first-ui").write_text("")
        out, err = child.communicate(timeout=30)
        self.assertEqual(child.returncode, 0, (out, err))
        self.assertIsNone(self.record()["context"])

    def test_the_record_names_what_the_services_were_started_from(self) -> None:
        app = put(self.d / "slot", build(self.d / "was"), "one")
        SSF.put(self.d, dict(self.record(), app=app))
        child = self.start()
        self.assertTrue(self.taken(child)["app_only"])
        self.replace()
        (self.d / "home").write_text("")
        child.communicate(timeout=30)
        kept = self.record()[app_only.SESSION_FIELD]
        self.assertEqual(
            (kept["bundle"], kept["receipt"]), ("a.b", app["receipt_sha256"])
        )

    def test_a_build_that_a_stopped_relaunch_left_is_named_once_it_runs(self) -> None:
        old = put(self.d / "slot", build(self.d / "was"), "one")
        receipt = {
            "app": "/builds/Hello.app",
            "app_name": "Hello.app",
            "bundle_id": "a.b",
            "executable": "Hello",
            "version": "2",
            "embedded_js_bundle": False,
            "entries": [],
        }
        new = put(self.d / "slot", build(self.d / "now"), json.dumps(receipt))
        SSF.put(self.d, dict(self.record(), app=old))
        child = self.start()  # with its services: what they run from is not known
        self.take(child)
        (self.d / "gen").write_text("2")
        (self.d / "app-pid").write_text(str(NEW))
        (self.d / "home").write_text("")
        child.communicate(timeout=30)
        app = self.record()["app"]
        self.assertEqual(
            (app["receipt_sha256"], app.get("version")), (new["receipt_sha256"], "2")
        )

    def test_a_new_app_that_crashes_is_reported_at_once(self) -> None:
        child = self.start()
        self.taken(child)
        self.replace()
        self.wait_for(
            child,
            lambda: not (self.d / "counter-text").exists(),
            "the new app was not seen",
        )
        (self.d / "app-pid").write_text("0")
        out, err = child.communicate(timeout=8)
        self.assertEqual(child.returncode, 3, (out, err))
        self.assertIn("the app (pid 5555) exited at its start", out)

    def test_a_new_app_that_hears_no_touch_is_a_failed_start(self) -> None:
        for argv, come in ((), "home"), (("--until", "first-ui"), "first-ui"):
            with self.subTest(come):
                self.setUp()
                child = self.start(*argv)
                self.taken(child)
                (self.frames / "client-pid.txt").write_text(f"{NEW}\n")
                (self.frames / "touch-refused.txt").write_text(f"{NEW}\n")
                self.replace()
                (self.d / come).write_text("")
                out, err = child.communicate(timeout=30)
                self.assertNotEqual(child.returncode, 0, (out, err))
                self.assertIn("(pid 5555) shows its picture and hears no touch", out)
                self.assertIn('"next": "frostline relaunch"', out)
                self.assertEqual(self.record()["state"], "ready")


if __name__ == "__main__":
    unittest.main()
