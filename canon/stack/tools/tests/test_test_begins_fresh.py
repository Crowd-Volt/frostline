"""A test run gets nothing back of the app's scene from before it, however often it is run on one phone; the app's settings and files stay, and
inside the run a later start finds the state, as on a simulator (appdata.py, begins_a_test and forget_scene)"""

import argparse
import importlib
import os
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir
from test_flow_maestro import F  # puts the tools on the path

appdata = importlib.import_module("appdata")

APP = "dev.example.app"
STATE = "home/Library/Saved Application State/" + APP + ".savedState"
KNOWN, SCENE = "KnownSceneSessions/data.data", appdata.KEPT_SCENE + "/data.data"


class SavedData(unittest.TestCase):
    def setUp(self) -> None:
        self.store = Path(scratch_dir(self.addCleanup)) / "device" / APP
        for name in (KNOWN, SCENE, "the-apps-own/data.data"):
            self.write(f"{STATE}/{name}")
        self.write("home/Documents/a.txt")
        self.write("home/Library/Preferences/dev.example.app.plist")
        self.write(f"{STATE.replace(APP, 'dev.example.other')}/{SCENE}")

    def write(self, name: str) -> None:
        path = self.store / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("kept")

    def files(self) -> set[str]:
        return {
            str(p.relative_to(self.store)) for p in self.store.rglob("*") if p.is_file()
        }

    def test_only_the_scene_of_this_app_goes(self) -> None:
        before = self.files()
        self.assertTrue(appdata.forget_scene(self.store, APP))
        self.assertEqual(
            before - self.files(), {f"{STATE}/{KNOWN}", f"{STATE}/{SCENE}"}
        )
        self.assertFalse(appdata.forget_scene(self.store, APP), "nothing left to go")

    def test_no_saved_data_is_no_error(self) -> None:
        self.assertFalse(appdata.forget_scene(self.store.with_name("none"), APP))

    def test_a_link_in_the_saved_home_is_not_followed(self) -> None:
        outside = Path(scratch_dir(self.addCleanup))
        (outside / "KnownSceneSessions").mkdir()
        (outside / KNOWN).write_text("somebody's")
        state = self.store / STATE
        state.rename(state.with_name("aside"))
        state.symlink_to(outside)
        self.assertFalse(appdata.forget_scene(self.store, APP))
        self.assertTrue((outside / KNOWN).exists())


class WhoseStart(unittest.TestCase):
    def test_the_callers_word_and_the_flows_own(self) -> None:
        person = argparse.Namespace()
        with mock.patch.dict(os.environ):
            os.environ.pop("FROSTLINE_KEPT_SCENE", None)
            self.assertFalse(appdata.begins_a_test(person))
            os.environ["FROSTLINE_KEPT_SCENE"] = "0"
            self.assertTrue(appdata.begins_a_test(person))
            later = argparse.Namespace(forget_scene=False)
            self.assertFalse(appdata.begins_a_test(later), "a later start in a flow")


class Flow(unittest.TestCase):
    def starts(self, text: str) -> list[bool]:
        """what each start of the app in the flow TEXT says of the scene from before it"""
        flow = Path(scratch_dir(self.addCleanup)) / "flow.yaml"
        flow.write_text(f"appId: {APP}\n---\n{text}")
        session = {"id": "s1", "state": "ready", "app": {"bundle_id": APP}}
        said: list[bool] = []

        def relaunch(a: argparse.Namespace) -> dict:
            said.append(a.forget_scene)
            return {"ok": True}

        asked: list[bool] = []

        def prepared(action: str, _s: dict, _a: dict, forget: bool = False) -> dict:
            if action == "take":
                asked.append(forget)
            return {}

        with mock.patch.multiple(
            F,
            read_session=lambda: session,
            live_session=lambda: session,
            supervisor_alive=lambda _: True,
            flow_launch_options=mock.Mock(),
            _prepared=prepared,
            app_pid=lambda _: 1,
            cmd_relaunch=relaunch,
        ):
            state: dict = {}
            for step in F.flow_load(flow)[1]:
                F.flow_step(session, step, flow.parent, state)
        self.assertEqual(asked, said, "a prepared phone is asked for the same start")
        return said

    def test_the_first_start_gets_nothing_back_and_a_later_one_does(self) -> None:
        self.assertEqual(self.starts("- launchApp\n" * 3), [True, False, False])

    def test_a_first_launch_that_keeps_the_running_app_is_the_flows_start(self) -> None:
        keeps = "- launchApp:\n    stopApp: false\n- launchApp\n"
        self.assertEqual(self.starts(keeps), [False])


if __name__ == "__main__":
    unittest.main()
