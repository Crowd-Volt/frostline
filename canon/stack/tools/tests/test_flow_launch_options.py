"""`launchApp` with arguments and permissions: what reaches the app, in which order, and what is said of the rest."""

import argparse
import json
import plistlib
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
        for asked, cleared, changes, left in (
            ({"camera": "allow"}, False, [("grant", "camera")], []),
            ({"medialibrary": "unset", "userTracking": "allow"}, False, [("reset", "media-library"), ("grant", "tracking")], []),
            ({"location": "inuse"}, False, [("grant", "location")], []),
            ({"location": "allow"}, False, [("grant", "location-always")], []),
            ({"location": "never"}, False, [("revoke", "location")], []),
            ({"camera": "deny"}, True, [("reset", "all"), ("revoke", "camera")], []),
            ({"faceid": "allow", "sms": "deny"}, True, [], ["faceid", "sms"]),
        ):  # fmt: skip
            with self.subTest(asked=asked, cleared=cleared):
                self.assertEqual(
                    F.MAE.permission_changes(asked, cleared), (changes, left)
                )
        for wrong in ({"camera": "maybe"}, {"camera": "always"}, {"all": "inuse"}, {"notifications": "always"}, "deny"):  # fmt: skip
            with self.assertRaises(ValueError, msg=str(wrong)):
                F.MAE.permission_changes(wrong)

    def test_all_is_what_maestro_sets_before_the_start(self) -> None:
        # its allPermissions in LocalSimulatorUtils.kt, without faceid and homekit, which a phone here keeps no answer for, and then simctl's location
        names = "calendar camera contacts media-library microphone motion photos reminders siri speech tracking".split()
        for word, change, place in (
            ("allow", "grant", ("grant", "location-always")),
            ("deny", "revoke", ("revoke", "location")),
            ("unset", "reset", ("reset", "location")),
        ):
            changes, left = F.MAE.permission_changes({"all": word})
            self.assertEqual(
                sorted(changes), sorted([*((change, n) for n in names), place]), word
            )
            self.assertEqual(left, [])
        changes, _ = F.MAE.permission_changes({"camera": "allow", "all": "deny"})
        self.assertEqual(
            [c for c in changes if c[1] == "camera"], [("grant", "camera")]
        )

    def test_a_cleared_app_has_what_all_leaves_alone_undecided(self) -> None:
        back = [("reset", "notifications"), ("reset", "photos-add")]
        for asked, changes in (
            ({"all": "deny"}, [("revoke", "all"), *back]),
            ({"all": "allow"}, [("grant", "all"), *back, ("grant", "location-always")]),
            ({"all": "deny", "camera": "allow"}, [("revoke", "all"), *back, ("grant", "camera")]),
            ({"all": "unset"}, [("reset", "all")]),
            ({"notifications": "deny"}, [("reset", "all")]),
        ):  # fmt: skip
            with self.subTest(asked=asked):
                self.assertEqual(F.MAE.permission_changes(asked, True), (changes, []))

    def test_notifications_are_an_answer_and_no_change(self) -> None:
        for asked, answer in (
            ({"all": "deny"}, "deny"),
            ({"all": "allow"}, "allow"),
            ({"all": "deny", "notifications": "allow"}, "allow"),
            ({"all": "allow", "notifications": "unset"}, None),
            ({"notifications": False}, "deny"),
            ({"camera": "deny"}, None),
        ):
            with self.subTest(asked=asked):
                self.assertEqual(F.MAE.notifications_answer(asked), answer)
                changes, _ = F.MAE.permission_changes(asked)
                self.assertNotIn("notifications", [service for _, service in changes])


class Question(unittest.TestCase):
    """the system's question for notifications while a flow reads the screen"""

    ALERT = {  # noqa: RUF012 - read only
        "state": "visible",
        "serial": 4,
        "title": "\u201cMine\u201d Would Like to Send You Notifications",
        "buttons": [
            {"title": "Don\u2019t Allow", "frame": [60, 500, 130, 40]},
            {"title": "Allow", "frame": [210, 500, 130, 40]},
        ],
    }

    def answered(
        self, answer: str | None, alert: dict[str, Any], *, stays: bool = False
    ) -> tuple[list[tuple[float, float]], bool, list[str]]:
        """where it tapped, whether the question is gone, and what the step says of it"""
        tapped: list[tuple[float, float]] = []
        clock = iter(range(100))
        with (
            mock.patch.multiple(
                F,
                _ready_to_tap=mock.Mock(),
                plan_tap=lambda x, y, **_: (x, y),
                send_plan=lambda _s, at: tapped.append(at),
                system_alert=lambda _s: alert if stays or not tapped else None,
            ),
            mock.patch.object(F.time, "monotonic", lambda: next(clock)),
            mock.patch.object(F.time, "sleep"),
        ):
            F.FLOW_NOTIFICATIONS.update(answer=answer, said=[], tapped=set())
            gone = F.flow_answers({"id": "s1"}, alert)
            if stays:
                self.assertFalse(F.flow_answers({"id": "s1"}, alert), "asked twice")
        self.addCleanup(F.FLOW_NOTIFICATIONS.update, answer=None, said=[], tapped=set())
        return tapped, gone, F.FLOW_NOTIFICATIONS["said"]

    def test_it_is_answered_by_its_button(self) -> None:
        deny = self.answered("deny", self.ALERT)
        self.assertEqual(deny[:2], ([(125.0, 520.0)], True))
        self.assertIn("Don\u2019t Allow", deny[2][0])
        self.assertEqual(self.answered("allow", self.ALERT)[0], [(275.0, 520.0)])

    def test_no_answer_and_other_questions_stay(self) -> None:
        camera = {
            **self.ALERT,
            "title": "\u201cMine\u201d Would Like to Access the Camera",
        }
        self.assertEqual(self.answered(None, self.ALERT), ([], False, []))
        self.assertEqual(self.answered("deny", camera), ([], False, []))

    def test_a_question_that_stays_is_tapped_once(self) -> None:
        tapped, gone, said = self.answered("allow", self.ALERT, stays=True)
        self.assertEqual((len(tapped), gone, said), (1, False, []))


class Starts(unittest.TestCase):
    def run_flow(
        self,
        *steps: str,
        runs: bool = True,
        answers: dict[str, dict] | None = None,
        asks: tuple[str, ...] = (),
        chosen: bool = False,
    ) -> tuple[list[str], dict[str, Any]]:
        """what the phone is asked for a flow of these launchApps, in order, and the last step's own words; RUNS: the app is up; ASKS: what its
        Info.plist says it may ask for; CHOSEN: the app is given with --app"""
        folder = Path(scratch_dir(self.addCleanup))
        flow = folder / "flow.yaml"
        flow.write_text(
            f"appId: {APP}\n---\n" + "".join(f"- launchApp: {s}\n" for s in steps)
        )
        app = folder / "slot" / "expanded" / "Mine.app"
        app.mkdir(parents=True)
        keys = {f"NS{name}UsageDescription": "We ask." for name in asks}
        (app / "Info.plist").write_bytes(plistlib.dumps(keys))
        where = {"dir": str(folder / "slot"), "app_name": "Mine.app"}
        where["source"] = str(app)
        session = {"id": "s1", "state": "ready", "app": {"bundle_id": APP, **where}}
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
            state: dict[str, Any] = {}
            if chosen:
                state["launch_selection"] = {"bundle_id": APP, "app": str(app)}
            for step in F.flow_load(flow)[1]:
                said = F.flow_step(session, step, flow.parent, state)
        self.state = state
        return did, said

    def setUp(self) -> None:
        now = {"answer": None, "default": False, "said": [], "tapped": set()}
        self.addCleanup(F.FLOW_NOTIFICATIONS.update, now)
        F.FLOW_NOTIFICATIONS.update(now)

    def test_without_permissions_all_that_the_app_asks_for_is_allowed(self) -> None:
        asks = ("Camera", "CalendarsFullAccess", "FaceID")
        did, said = self.run_flow("{}", asks=asks)
        self.assertEqual(did, ["grant calendar", "grant camera", "start []"])
        self.assertEqual(said["permissions"], ["grant calendar", "grant camera"])
        self.assertEqual(said["permissions_by"], "default: allow")
        self.assertEqual(said["permissions_left"], ["faceid"])
        self.assertEqual(F.FLOW_NOTIFICATIONS["answer"], "allow")
        self.assertEqual(self.run_flow("{}", asks=asks, chosen=True), (did, said))

    def test_an_app_that_asks_for_nothing_starts_as_before(self) -> None:
        for step in ("{}", "{clearState: true}"):
            did, said = self.run_flow(step)
            self.assertEqual(did[0], "prepared phone")
            self.assertNotIn("permissions", said)
            self.assertEqual(F.FLOW_NOTIFICATIONS["answer"], "allow")

    def test_what_is_allowed_is_not_set_again(self) -> None:
        set_once = ["grant camera", "start []"]
        did, said = self.run_flow("{}", "{}", asks=("Camera",))
        self.assertEqual(did, [*set_once, "prepared phone", "start []"])
        self.assertNotIn("permissions", said)
        did, _ = self.run_flow("{}", "{clearState: true}", asks=("Camera",))
        again = ["reset all", "grant camera", "start cleared, keeps permissions []"]
        self.assertEqual(did, [*set_once, *again])
        did, _ = self.run_flow("{permissions: {camera: deny}}", "{}", asks=("Camera",))
        self.assertEqual(did, ["revoke camera", "start []", *set_once])

    def test_what_the_flow_names_wins_over_the_default(self) -> None:
        for asked, did in (
            ("{all: unset}", "reset camera"),
            ("{camera: deny}", "revoke camera"),
        ):
            done, said = self.run_flow(f"{{permissions: {asked}}}", asks=("Camera",))
            self.assertIn(did, done)
            self.assertNotIn("grant camera", done)
            self.assertNotIn("permissions_by", said)
            self.assertIsNone(F.FLOW_NOTIFICATIONS["answer"])

    def test_a_default_that_cannot_be_set_is_told_and_fails_nothing(self) -> None:
        broken = {"ok": False, "error": "device-failed", "message": "broken"}
        _, said = self.run_flow(
            "{}", asks=("Camera", "Siri"), answers={"camera": broken}
        )
        self.assertEqual(said["permissions"], ["grant siri"])
        self.assertEqual(said["permissions_left"], ["camera"])

    def test_up_state_started_the_app_for_this_flow(self) -> None:
        with mock.patch.dict(F.os.environ, {"FROSTLINE_FLOW_STARTED": "1"}):
            self.assertEqual(self.run_flow("{}")[0], [])
            self.assertEqual(
                self.run_flow("{}", "{}")[0], ["prepared phone", "start []"]
            )
            did, _ = self.run_flow("{}", asks=("Camera",))
            self.assertEqual(did, ["grant camera", "start []"])
            did, _ = self.run_flow("{clearState: true}")
            self.assertEqual(did[-1], "start cleared []")

    def test_a_missed_question_says_why_it_did_not_come(self) -> None:
        self.run_flow("{}", asks=("Camera",))
        for text in ("Allow", "Allow While Using App", "Ask App Not to Track"):
            self.assertIn(
                "{permissions: {all: unset}}",
                F.flow_no_question(self.state, {"text": text}),
            )
        for sought in ({"text": "Log in"}, {"id": "allow"}):
            self.assertEqual(F.flow_no_question(self.state, sought), "")
        self.run_flow("{}")
        self.assertEqual(F.flow_no_question(self.state, {"text": "Allow"}), "")
        self.run_flow("{permissions: {camera: allow}}", asks=("Camera",))
        self.assertEqual(F.flow_no_question(self.state, {"text": "Allow"}), "")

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
        back = ["reset notifications", "reset photos-add"]
        self.assertEqual(
            did, ["revoke all", *back, "start cleared, keeps permissions []"]
        )

    def test_an_app_that_is_down_starts_first(self) -> None:
        did, _ = self.run_flow(
            "{clearState: true, permissions: {all: deny}}", runs=False
        )
        back = ["reset notifications", "reset photos-add"]
        self.assertEqual(did, ["start cleared []", "revoke all", *back, "start []"])

    def test_the_answer_is_there_before_the_app_starts(self) -> None:
        for asked, answer in (("{all: deny}", "deny"), ("{camera: allow}", None)):
            F.FLOW_NOTIFICATIONS["answer"] = "allow"
            did, _ = self.run_flow(f"{{permissions: {asked}}}")
            self.assertEqual(F.FLOW_NOTIFICATIONS["answer"], answer)
            self.assertNotIn("revoke notifications", did)
        F.FLOW_NOTIFICATIONS["answer"] = None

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
