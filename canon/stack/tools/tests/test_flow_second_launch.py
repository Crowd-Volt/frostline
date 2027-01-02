"""A flow that starts the phone itself: each later `launchApp` starts the app again, as on a phone that was up before the flow."""

import argparse
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from _scratch import scratch_dir
from test_flow_maestro import F

APP = "dev.test.mine"


class SecondLaunch(unittest.TestCase):
    def run_flow(self, *steps: str, up: bool) -> list[str]:
        """how the app was started by a flow of these steps, in order; UP: the phone was there before the flow"""
        folder = Path(scratch_dir(self.addCleanup))
        (folder / "flow.yaml").write_text(
            f"appId: {APP}\n---\n" + "".join(f"- {step}\n" for step in steps)
        )
        session = {"id": "s1", "state": "ready", "app": {"bundle_id": APP}}
        now = [session if up else None]
        did: list[str] = []

        def start(a: argparse.Namespace) -> dict[str, Any]:
            now[0] = session
            did.append("phone" + " cleared" * a.clear_state)
            return {"ok": True, "session": "s1", "up_s": 3.0}

        def relaunch(a: argparse.Namespace) -> dict[str, Any]:
            did.append("app" + " cleared" * a.clear_state)
            return {"ok": True}

        header, todo = F.flow_load(folder / "flow.yaml")
        with mock.patch.multiple(
            F,
            read_session=lambda: now[0],
            live_session=lambda **_: session,
            supervisor_alive=lambda _: True,
            flow_launch_options=mock.Mock(),
            _prepared=lambda *_: {},
            _launch_up=start,
            app_pid=lambda _: 1,
            cmd_relaunch=relaunch,
        ):
            env = F.MAE.Env({})
            F._FlowRun(lambda _: folder, env).run(
                todo, env.child(header.get("env") or {})
            )
        return did

    def test_a_later_launch_starts_the_app_again(self) -> None:
        for steps, later in (
            (("launchApp", "launchApp"), "app"),
            (("launchApp", "launchApp: {clearState: true}"), "app cleared"),
            (("launchApp", "clearState", "launchApp"), "app cleared"),
            (("launchApp", "killApp", "launchApp"), "app"),
        ):
            with self.subTest(steps=steps):
                self.assertEqual(self.run_flow(*steps, up=True), ["app", later])
                self.assertEqual(self.run_flow(*steps, up=False), ["phone", later])

    def test_an_app_that_shall_go_on_goes_on(self) -> None:
        steps = ("launchApp", "launchApp: {stopApp: false}")
        self.assertEqual(self.run_flow(*steps, up=False), ["phone"])


if __name__ == "__main__":
    unittest.main()
