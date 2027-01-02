"""`launchApp` with arguments and permissions: what reaches the app, in which order, and what is said of the rest."""

import argparse
import json
import subprocess
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from _scratch import scratch_dir
from test_flow_maestro import F

APP = "dev.test.mine"


class Words(unittest.TestCase):
    def test_arguments_are_written_as_maestro_writes_them_on_ios(self) -> None:
        asked = {"isTest": "1", "-count": 3, "on": True, "Off": False}
        self.assertEqual(
            F.MAE.launch_arguments(asked),
            ["-isTest", "1", "-count", "3", "on", "true", "Off", "false"],
        )
        for wrong in ("x", ["x"], {"a": "b\nc"}):
            with self.assertRaises(ValueError, msg=str(wrong)):
                F.MAE.launch_arguments(wrong)

    def test_permissions_become_changes_of_the_privacy_command(self) -> None:
        revoke_all = ("revoke", "all")
        for asked, cleared, changes, left in (
            ({"all": "deny"}, True, [revoke_all], []),
            ({"all": "allow"}, False, [("grant", "all"), ("grant", "location-always")], []),
            ({"camera": "allow", "all": "deny"}, False, [revoke_all, ("grant", "camera")], []),
            ({"medialibrary": "unset", "userTracking": "allow"}, False, [("reset", "media-library"), ("grant", "tracking")], []),
            ({"location": "inuse"}, False, [("grant", "location")], []),
            ({"location": "never"}, False, [("revoke", "location")], []),
            ({"camera": "deny"}, True, [("reset", "all"), ("revoke", "camera")], []),
            ({"faceid": "allow", "sms": "deny"}, True, [], ["faceid", "sms"]),
        ):  # fmt: skip
            with self.subTest(asked=asked, cleared=cleared):
                self.assertEqual(
                    F.MAE.permission_changes(asked, cleared), (changes, left)
                )
        for wrong in ({"camera": "maybe"}, {"camera": "always"}, {"all": "inuse"}, "deny"):  # fmt: skip
            with self.assertRaises(ValueError, msg=str(wrong)):
                F.MAE.permission_changes(wrong)


class Starts(unittest.TestCase):
    def run_flow(
        self, step: str, *, runs: bool = True, answers: dict[str, dict] | None = None
    ) -> tuple[list[str], dict[str, Any]]:
        """what the phone is asked for a flow of this one launchApp, in order, and the step's own words; RUNS: the app is up"""
        flow = Path(scratch_dir(self.addCleanup)) / "flow.yaml"
        flow.write_text(f"appId: {APP}\n---\n- launchApp: {step}\n")
        session = {"id": "s1", "state": "ready", "app": {"bundle_id": APP}}
        did: list[str] = []
        up = [runs]

        def relaunch(a: argparse.Namespace) -> dict[str, Any]:
            up[0] = True
            words = " ".join(getattr(a, "app_arguments", []))
            kept = ", keeps permissions" * getattr(a, "keep_permissions", False)
            did.append(f"start{' cleared' * a.clear_state}{kept} [{words}]")
            return {"ok": True}

        def front(argv: list[str], **_: object) -> subprocess.CompletedProcess[str]:
            self.assertTrue(up[0], "a permission is set on an app that runs")
            self.assertEqual((argv[-5], argv[-3], argv[-1]), ("privacy", APP, "--json"))
            did.append(f"{argv[-4]} {argv[-2]}")
            said = (answers or {}).get(argv[-2], {"ok": True})
            return subprocess.CompletedProcess(
                argv, 0 if said.get("ok") else 1, json.dumps(said) + "\n", ""
            )

        def prepared(action: str, _s: dict, a: dict, _f: bool = False) -> dict:  # noqa: FBT002 - as the engine calls it
            did.append("prepared phone") if action == "take" and not (
                a.get("arguments") or a.get("permissions")
            ) else None
            return {}

        with (
            mock.patch.multiple(
                F,
                read_session=lambda: session,
                live_session=lambda: session,
                supervisor_alive=lambda _: True,
                flow_launch_options=mock.Mock(),
                _prepared=prepared,
                app_pid=lambda _: 1 if up[0] else None,
                cmd_relaunch=relaunch,
            ),
            mock.patch.object(F.subprocess, "run", front),
        ):
            said = F.flow_step(session, F.flow_load(flow)[1][0], flow.parent, {})
        return did, said

    def test_the_arguments_are_of_this_start(self) -> None:
        did, said = self.run_flow("{arguments: {isTest: '1'}}")
        self.assertEqual(did, ["start [-isTest 1]"])
        self.assertEqual(said["arguments"], 2)
        self.assertEqual(self.run_flow("{clearState: false}")[0][-1], "start []")

    def test_the_permissions_are_set_before_the_start(self) -> None:
        did, said = self.run_flow("{permissions: {camera: deny}}")
        self.assertEqual(did, ["revoke camera", "start []"])
        self.assertEqual(said["permissions"], ["revoke camera"])

    def test_a_cleared_start_keeps_only_what_was_asked_for(self) -> None:
        did, _ = self.run_flow("{clearState: true, permissions: {camera: deny}}")
        self.assertEqual(
            did, ["reset all", "revoke camera", "start cleared, keeps permissions []"]
        )
        did, _ = self.run_flow("{clearState: true, permissions: {all: deny}}")
        self.assertEqual(did, ["revoke all", "start cleared, keeps permissions []"])

    def test_an_app_that_is_down_starts_first(self) -> None:
        did, _ = self.run_flow(
            "{clearState: true, permissions: {all: deny}}", runs=False
        )
        self.assertEqual(did, ["start cleared []", "revoke all", "start []"])

    def test_an_app_that_goes_on_gets_permissions_and_no_arguments(self) -> None:
        did, said = self.run_flow(
            "{stopApp: false, arguments: {a: '1'}, permissions: {camera: allow}}"
        )
        self.assertEqual(did, ["grant camera"])
        self.assertIn("not given", said["arguments"])

    def test_what_the_phone_has_not_is_told_and_a_failure_ends_the_step(self) -> None:
        none = {"ok": False, "error": "unsupported", "message": "no location service"}
        _, said = self.run_flow(
            "{permissions: {location: always, faceid: allow}}",
            answers={"location-always": none},
        )
        self.assertEqual(said["permissions_left"], ["faceid", "location-always"])
        with self.assertRaisesRegex(F.StepFailed, "revoke camera failed: broken"):
            self.run_flow(
                "{permissions: {camera: deny}}",
                answers={"camera": {"ok": False, "message": "broken"}},
            )

    def test_a_wrong_word_is_refused_before_the_run(self) -> None:
        for step in ("{permissions: {camera: maybe}}", "{arguments: [a, b]}"):
            with self.assertRaises(F.FlowSpecError, msg=step):
                self.run_flow(step)


if __name__ == "__main__":
    unittest.main()
