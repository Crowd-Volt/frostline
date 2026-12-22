"""`relaunch` replaces the app's process alone when that gives the same result, restarts the device's services when it must, and
says which it did and why. The relaunch runs as in test_relaunch_interrupted; the test plays the runner and DisplayHost."""

import argparse
import json
import os
import plistlib
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import frostline_core as core  # noqa: E402
import session_store_fake as SSF  # noqa: E402
import test_relaunch_interrupted as TRI  # noqa: E402
from frostline_commands import app_only  # noqa: E402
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
        self.was = build(self.d / "slot" / "expanded")
        (self.d / "frames").mkdir()
        (self.d / "frames" / app_only.READY).write_text(
            json.dumps({"provider_pid": os.getpid()})
        )
        self.session = {"app": {"dir": str(self.d / "slot"), "app_name": "Hello.app"}}
        self.held = None
        self.host = SimpleNamespace(
            _device_host=lambda s: True,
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
            (info, "Info.plist changed"),
            (broken, "the build could not be read"),
        ):
            with self.subTest(said):
                self.assertIn(said, self.why(app) or "")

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
            watch.app_replaced()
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
        self.assertIn("the relaunched app exited", out)


if __name__ == "__main__":
    unittest.main()
