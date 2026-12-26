"""`relaunch --app`'s step 8 compares a new build's needs (services, WebKit bridge, view services) with what the session STARTED
with, since the device host keeps those for the whole session. A session that started with a WebKit build of its app, relaunched
with a plain build of the same app, may go back: the check reads the start (up_decisions, kept from the first relaunch), not the
build running now. Every build here has the session's bundle id (`relaunch --app` takes only builds of the session's own app)."""

import ast
import hashlib
import json
import os
import shutil
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import frostline_errors as ERR
from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent
BID = "b.app"  # every build below is a build of the session's one app


class Fail(Exception):
    def __init__(self, code: str, message: str, **kw: object) -> None:
        super().__init__(message)
        self.code, self.kw = code, kw


class FakeLaunch:
    """launch.py's rules, by name: an app whose name starts with Web links WebKit; nothing needs the services"""

    @staticmethod
    def app_links_webkit(d: str, *frameworks: bytes) -> str | None:
        names = [p.name for p in (Path(d) / "expanded").iterdir()]
        return (
            None
            if frameworks
            else next(("WebKit" for n in names if n.startswith("Web")), None)
        )

    @staticmethod
    def app_services_need(d: str) -> None:
        return None


class RelaunchBackToTheStartApp(unittest.TestCase):
    def setUp(self) -> None:
        self.d = Path(scratch_dir(self.addCleanup))
        self.apps = self.d / "apps"
        self.store = self.d / "store"
        self.session: dict = {}
        tree = ast.parse((HERE.parent / "frostline_core.py").read_text())
        fns: list[ast.stmt] = [
            n
            for n in tree.body
            if isinstance(n, ast.FunctionDef)
            and n.name
            in ("_relaunch_stage_locked", "_relaunch_after", "_relaunch_same_app")
        ]
        self.ns: dict[str, Any] = {
            "os": os,
            "json": json,
            "ERR": ERR,
            "Path": Path,
            "Fail": Fail,
            "APPS": self.store,
            "CANON": self.d,
            "_device_host": lambda s: True,
            "_resolve_caller_app": lambda a, app: app,
            "H": SimpleNamespace(
                read_app_plist=lambda app: {"CFBundleIdentifier": BID},
                FILED_BUILD="",
            ),
            "unreadable_why": lambda app: None,
            "_launch_module": lambda: FakeLaunch,
            "_metal_mismatch": lambda *a: False,
            "_session_metal_on": lambda s: False,
            "_new_app_metal_on": lambda *a: False,
            "_stage_live": self.stage,
            "read_session": lambda: dict(self.session),
            "write_session": self.write,
            "prune_staged": lambda *a, **k: [],
            "show_to_tree": lambda *a: None,
            "_remove_replaced": lambda slot: None,
            "_app_for_device": lambda *a, **k: None,
        }
        (self.d / "core.json").write_text("{}")
        exec(
            compile(ast.Module(body=fns, type_ignores=[]), "frostline_core.py", "exec"),
            self.ns,
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.d, ignore_errors=True)

    def app(self, name: str) -> Path:
        app = self.apps / (name + ".app")
        app.mkdir(parents=True, exist_ok=True)
        (app / "Info.plist").write_text("<plist/>")
        return app

    def stage(self, app: Path) -> tuple[Path, str, dict, dict]:
        slot = self.store / ("slot-" + Path(app).stem)
        (slot / "expanded").mkdir(parents=True, exist_ok=True)
        if not (slot / "expanded" / Path(app).name).exists():
            os.symlink(str(app), slot / "expanded" / Path(app).name)
        (slot / "receipt.json").write_text("{}")
        rc = {
            "app": str(app),
            "app_name": Path(app).name,
            "bundle_id": BID,
            "executable": Path(app).stem,
            "embedded_js_bundle": None,
            "entries": [],
        }
        return slot, "digest", rc, {}

    def write(self, cur: dict, fields: tuple[str, ...] = ()) -> None:
        for f in fields:
            self.session[f] = cur.get(f)

    def test_the_record_and_the_answer_name_the_new_build(self) -> None:
        slot, *_ = self.stage(self.app("Plain"))
        self.session = {
            "variant": "device",
            "app": {"dir": str(slot), "bundle_id": BID, "signature": "the old one"},
        }
        self.relaunch(self.app("Plain"))
        empty = hashlib.sha256(b"").hexdigest()  # stage's receipt names no file
        self.assertEqual(self.session["app"]["signature"], empty)
        self.assertEqual(self.answer["app"]["signature"], empty)

    def relaunch(self, app: Path) -> None:
        a = type("A", (), {"app": str(app)})()
        staged = self.ns["_relaunch_stage_locked"](dict(self.session), a)
        self.answer = self.ns["_relaunch_after"](dict(self.session), staged)

    def test_a_webkit_build_may_give_way_to_a_plain_build_and_back(self) -> None:
        web, plain = self.app("WebHost"), self.app("Plain")
        slot, *_ = self.stage(web)  # as `up` staged the app it started with
        self.session = {
            "variant": "device",
            "app": {"dir": str(slot), "bundle_id": BID},
        }
        self.relaunch(plain)  # a need that went away is fine
        self.assertEqual(self.session["app"]["dir"], str(self.store / "slot-Plain"))
        self.relaunch(web)  # back to the start app: the bridge has run all along
        self.assertEqual(self.session["app"]["dir"], str(self.store / "slot-WebHost"))
        self.assertEqual(self.session["up_decisions"]["webkit"], "WebKit")

    def test_a_plain_session_still_refuses_a_webkit_app(self) -> None:
        plain, web = self.app("Plain"), self.app("WebHost")
        slot, *_ = self.stage(plain)
        self.session = {
            "variant": "device",
            "app": {"dir": str(slot), "bundle_id": BID},
        }
        with self.assertRaises(Fail) as refused:
            self.relaunch(web)
        self.assertIn("did not start with (webkit: WebKit)", str(refused.exception))
        self.assertEqual(
            ERR.settled(refused.exception.kw)["next"], "frostline status"
        )  # nothing ends the device
        self.relaunch(
            self.app("Other")
        )  # the start is kept from the first switch, whichever app runs after it
        with self.assertRaises(Fail):
            self.relaunch(web)


if __name__ == "__main__":
    unittest.main()
