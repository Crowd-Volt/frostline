"""`relaunch --app` takes a new build of the session's own app. The device keeps that app's saved data, home and caches, so a
build of another app (another bundle id) is refused with app-differs and a `next` to start it with its own `up`, before its
build is staged or shown to the device. A new build of the same app goes on as before."""

import ast
import json
import os
import plistlib
import shlex
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import frostline_devices as DEV
import frostline_errors as ERR
from _scratch import scratch_dir
from frostline_appstage import filed_tree

HERE = Path(__file__).resolve().parent


class Fail(Exception):
    def __init__(self, kind: str, message: str, **extra: object) -> None:
        super().__init__(message)
        self.kind, self.extra = kind, extra


def _load(calls: list[tuple[str, object]]) -> dict[str, Any]:
    tree = ast.parse((HERE.parent / "frostline_core.py").read_text())
    names = {
        "_relaunch_stage_locked",
        "_relaunch_same_app",
        "_app_for_device",
        "_same_up_on_device",
    }
    body: list[ast.stmt] = [
        n
        for n in tree.body
        if (isinstance(n, ast.FunctionDef) and n.name in names)
        or (isinstance(n, ast.Assign) and ast.unparse(n.targets[0]) == "NEXT_BY_KIND")
    ]

    def read_app_plist(root: str | Path) -> dict[str, Any] | None:
        try:
            return plistlib.loads((Path(root) / "Info.plist").read_bytes())
        except (OSError, ValueError):
            return None

    def stage_live(app: str) -> tuple[Path, str, dict[str, str], dict[str, int]]:
        calls.append(("stage", app))
        tree = filed_tree(app, ns["H"].FILED_BUILD, Fail)  # as the real one
        bid = (read_app_plist(tree) or {})["CFBundleIdentifier"]
        slot = Path(app).parent / "slot"
        return slot, "digest", {"bundle_id": bid, "app_name": Path(app).name}, {}

    def launch_module() -> None:
        raise RuntimeError("no launch rules in this test")

    ns: dict[str, Any] = {
        "os": os,
        "shlex": shlex,
        "json": json,
        "Path": Path,
        "Fail": Fail,
        "ERR": ERR,
        "contextlib": __import__("contextlib"),
        "H": SimpleNamespace(read_app_plist=read_app_plist, FILED_BUILD=""),
        "_device_host": lambda s: True,
        "_resolve_caller_app": lambda a, name: name,
        "unreadable_why": lambda path: None,
        "_launch_module": launch_module,
        "_stage_live": stage_live,
        "show_to_tree": lambda s, shown: calls.append(("show", shown)),
        "_remove_replaced": lambda slot: None,
        "APPS": Path("/nonexistent"),
        "DEV": DEV,
        "DEVICE": None,
        "_devices_dir": lambda: HERE.parents[1] / "devices",
    }
    exec(
        compile(ast.Module(body=body, type_ignores=[]), "frostline_core.py", "exec"), ns
    )
    return ns


class RelaunchAppDiffers(unittest.TestCase):
    def setUp(self) -> None:
        self.d = Path(scratch_dir(self.addCleanup))
        self.calls: list[tuple[str, object]] = []
        self.ns = _load(self.calls)
        self.session = {
            "variant": "device",
            "app": {"bundle_id": "com.example.first", "display": "First"},
        }

    def build(self, name: str, bundle_id: str) -> str:
        app = self.d / name / f"{name}.app"
        app.mkdir(parents=True)
        (app / "Info.plist").write_bytes(
            plistlib.dumps(
                {"CFBundleIdentifier": bundle_id, "CFBundleExecutable": name}
            )
        )
        return str(app)

    def relaunch(self, app: str) -> dict[str, Any]:
        return self.ns["_relaunch_stage_locked"](self.session, SimpleNamespace(app=app))

    def test_a_build_of_another_app_is_refused_before_it_is_staged_or_shown(
        self,
    ) -> None:
        other = self.build("Second", "com.example.second")
        with self.assertRaises(Fail) as caught:
            self.relaunch(other)
        self.assertEqual(caught.exception.kind, "app-differs")
        self.assertEqual(caught.exception.extra.get("bundle_id"), "com.example.second")
        self.assertEqual(
            caught.exception.extra.get("session_bundle_id"), "com.example.first"
        )
        said = ERR.settled(caught.exception.extra)
        self.assertEqual(
            (said["next"], said.get("or")), ("frostline status", None)
        )  # the core may have handed the build over by a path of its own: no step names it
        self.assertNotIn(other, said["hint"])
        self.assertEqual(self.calls, [])  # nothing staged, nothing shown to the device

    def test_a_build_for_iphone_only_is_refused_on_an_ipad_before_it_is_staged(
        self,
    ) -> None:
        build = self.build("First", "com.example.first")
        plist = Path(build) / "Info.plist"
        plist.write_bytes(
            plistlib.dumps(
                {**plistlib.loads(plist.read_bytes()), "UIDeviceFamily": [1]}
            )
        )
        self.session["device_type"] = {"id": "ipad-a16"}
        with self.assertRaises(Fail) as caught:
            self.relaunch(build)
        self.assertEqual(caught.exception.kind, "unsupported")
        said = ERR.settled(caught.exception.extra)
        self.assertEqual(said["next"], "frostline status")
        self.assertTrue(
            said["hint"].endswith("start the app again with --device-type iphone-17")
        )
        self.assertEqual(self.calls, [])  # nothing staged, nothing shown to the device
        self.session["device_type"] = {"id": "iphone-17"}
        self.relaunch(build)
        self.assertEqual(self.calls[0], ("stage", build))

    def test_the_next_step_names_the_device_of_the_call(self) -> None:
        """and never the command that ends a device: a plain `down` ended another one than the one of the call"""
        other = self.build("Second", "com.example.second")
        for host in (True, False):
            self.ns["_device_host"] = lambda s, host=host: host
            with self.assertRaises(Fail) as caught:
                self.relaunch(other)
            said = ERR.settled(caught.exception.extra, "d2")
            self.assertEqual(said["next"], "frostline --device d2 status")
            self.assertNotIn("frostline", said["hint"])

    def test_a_build_filed_over_the_callers_is_not_taken_for_the_callers_app(
        self,
    ) -> None:
        """two folders of one name (every Flutter app is a Runner.app): refused as `filed_now`, never as app-differs"""
        self.ns["H"].FILED_BUILD = "1-1"  # what the core filed for this relaunch
        with self.assertRaises(Fail) as caught:
            self.relaunch(self.build("Second", "com.example.second"))
        self.assertEqual(caught.exception.kind, "busy")
        self.assertEqual(caught.exception.extra.get("filed_now"), "com.example.second")
        self.assertEqual(self.calls, [])

    def test_the_callers_build_is_read_where_the_core_moved_it(self) -> None:
        """the build under the name is another app now, the caller's own lies aside: that one is checked and staged"""
        filed = Path(self.build("Runner", "com.example.first"))
        st = filed.stat()
        self.ns["H"].FILED_BUILD = f"{st.st_ino:x}-{st.st_ctime_ns:x}"
        aside = filed.parent / f".removed-{self.ns['H'].FILED_BUILD}"
        aside.mkdir()
        filed.rename(aside / filed.name)
        other = Path(self.build("Runner", "com.example.second")) / "Info.plist"
        phone = {**plistlib.loads(other.read_bytes()), "UIDeviceFamily": [1]}
        other.write_bytes(plistlib.dumps(phone))
        self.session["device_type"] = {"id": "ipad-a16"}
        self.relaunch(str(filed))
        self.assertEqual(self.calls[0], ("stage", str(filed)))

    def test_no_step_names_the_path_and_the_message_quotes_it(self) -> None:
        other = self.build("Second; touch pwned", "com.example.second")
        with self.assertRaises(Fail) as caught:
            self.relaunch(other)
        said = ERR.settled(caught.exception.extra)
        self.assertNotIn("pwned", " ".join(ERR.commands_of(said)) + said["hint"])
        self.assertIn(shlex.quote(other), str(caught.exception))
        self.assertEqual(self.calls, [])

    def test_a_session_without_the_device_host_names_no_path_either(self) -> None:
        self.ns["_device_host"] = lambda s: False
        app = self.build("First", "com.example.first")
        with self.assertRaises(Fail) as caught:
            self.relaunch(app)
        said = ERR.settled(caught.exception.extra)
        self.assertEqual((said["next"], said.get("or")), ("frostline status", None))
        self.assertIn("with --dev", said["hint"])
        self.assertNotIn(app, str(said))

    def test_a_session_that_recorded_no_app_id_refuses_any_build(self) -> None:
        for app in ({}, {"display": "First"}, {"bundle_id": ""}):
            with self.subTest(app=app):
                self.session["app"] = app
                with self.assertRaises(Fail) as caught:
                    self.relaunch(
                        self.build(
                            "First" + str(len(self.calls)) + str(id(app)),
                            "com.example.first",
                        )
                    )
                self.assertEqual(caught.exception.kind, "app-differs")
                self.assertIn("recorded no app id", str(caught.exception))
                self.assertEqual(self.calls, [])

    def test_a_new_build_of_the_same_app_goes_on(self) -> None:
        same = self.build("First", "com.example.first")
        out = self.relaunch(same)
        self.assertEqual([c[0] for c in self.calls], ["stage", "show"])
        self.assertEqual(out["receipt"]["bundle_id"], "com.example.first")

    def test_the_class_is_registered(self) -> None:
        self.assertIn("app-differs", ERR.ERROR_CLASSES)


if __name__ == "__main__":
    unittest.main()
