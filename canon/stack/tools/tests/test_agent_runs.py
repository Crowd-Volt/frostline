"""SEC-2780 R1: d.run.show() and d.run.list() of an agent session with no scoped token give only its own session's last run, by
the rule the Go core applies to an agent's logs and report (custody.go ReachRun, logs_run.go runArg). The cases are one file that
the Go tests read too (go/service/verbs/observe/testdata/agent_runs.json), so the two sides cannot drift apart. A scoped token
keeps its own rule: the runs made on its device, by name too."""

import json
import os
import tempfile
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

import frostline_run as RUN
import frostline_run_policy as AUTH
import frostline_runs as FRU

CASES = json.loads(
    (
        Path(__file__).resolve().parents[3]
        / "go/service/verbs/observe/testdata/agent_runs.json"
    ).read_text()
)


class FakeClock:
    """the policy module's clock in a test: sleep advances it; nothing else reads it"""

    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += max(0.0, seconds)


class Box:
    """the box's run folders and the call device's session record, and a `frostline` client answering run show and run list over
    them as the core does (frostline_core._run_arg and _list_runs: frostline_runs.resolve and list_runs)"""

    def __init__(
        self, folder: Path, runs: list[str], record: str | None, device: str = ""
    ) -> None:
        self.runs, self.calls = folder / "runs", []
        self.runs.mkdir()
        for age, name in enumerate(runs):  # newest first
            (self.runs / name).mkdir()
            stamp = time.time() - 10 * (age + 1)
            os.utime(self.runs / name, (stamp, stamp))
        self.record = (
            None
            if record is None
            else {"run": str(self.runs / record), "device": device or "solo"}
        )

    def __call__(self, argv: list[str], run_id: str, **_: object) -> dict[str, Any]:
        self.calls.append(argv)
        words = [word for word in argv if word != "--json"]
        if words[0] == "--device":
            words = words[2:]
        if words[:2] == ["run", "show"]:
            found, how = FRU.resolve(
                words[2] if words[2:] else None, self.runs, self.record
            )
            if found is None:
                return {
                    "ok": False,
                    "cmd": "run",
                    "error": "not-found",
                    "message": how,
                    "next": "frostline run list",
                }
            return {
                "ok": True,
                "cmd": "run",
                "run": found.name,
                "found_by": how,
                "state": "ended",
            }
        assert words[0] == "run" and "list" in words, (
            words
        )  # a scoped list puts its --limit first (list_limit)
        limit = next(
            (int(w.split("=", 1)[1]) for w in words if w.startswith("--limit=")), 20
        )
        rows = FRU.list_runs(self.runs, limit)
        return {"ok": True, "cmd": "run", "runs": rows, "count": len(rows)}


class AnAgentReadsOnlyItsOwnRun(unittest.TestCase):
    def answer(
        self, case: dict[str, Any], path: str = "run.show"
    ) -> tuple[dict[str, Any], Box]:
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        box = Box(
            folder, case.get("runs", CASES["runs"]), case["record"], case["device"]
        )
        broker = RUN.Broker(
            box, run_id="r-agent", device=case["device"] or None, journal=False
        )
        options = (
            {"name": case["ask"]}
            if case["ask"] is not None and path == "run.show"
            else {}
        )
        reply = broker.handle(
            {"op": "device", "args": {"path": path, "options": options}}
        )
        return reply, box

    def check(self, case: dict[str, Any]) -> None:
        reply, box = self.answer(case)
        want = case["want"]
        if "run" in want:
            self.assertEqual(
                (reply["ok"], reply.get("run")), (True, want["run"]), reply
            )
        else:
            self.assertEqual(
                (
                    reply["ok"],
                    reply.get("error"),
                    reply.get("message"),
                    reply.get("next"),
                ),
                (False, want["error"], want["message"], want["next"]),
                reply,
            )
        if case["ask"] is not None:
            self.assertFalse(
                [argv for argv in box.calls if argv[-1] == case["ask"]],
                "a named run reached the client",
            )
        if "list" in case:
            listed, _ = self.answer(case, "run.list")
            self.assertTrue(listed["ok"], listed)
            self.assertEqual([row["run"] for row in listed["runs"]], case["list"])
            self.assertEqual(listed["count"], len(case["list"]))

    def cases(self, *names: str) -> list[dict[str, Any]]:
        chosen = [c for c in CASES["cases"] if c["case"] in names]
        self.assertEqual(len(chosen), len(names))
        return chosen

    def test_with_no_session_record_of_its_own_the_last_run_is_not_found(
        self,
    ) -> None:
        """the newest run on the box is another agent session's: never read as this session's last run, nor listed"""
        for case in self.cases(
            "no session record of its own",
            "no session record of its own, on a named device",
            "a record whose run folder is gone",
            "a record that names a kit launch",
        ):
            with self.subTest(case["case"]):
                self.check(case)
                reply, _ = self.answer(case)
                self.assertNotIn("r-other-agent", json.dumps(reply))

    def test_its_own_sessions_run_is_read_and_listed(self) -> None:
        for case in self.cases(
            "its own session's run", "its own session's run, on a named device"
        ):
            with self.subTest(case["case"]):
                self.check(case)

    def test_another_sessions_run_is_refused_by_name(self) -> None:
        for case in self.cases(
            "another session's run by name",
            "another session's run by name, with no record of its own",
        ):
            with self.subTest(case["case"]):
                self.check(case)

    def test_every_case_is_answered_as_the_go_core_answers_it(self) -> None:
        """the Go tests read the same file (TestAnAgentsLastRunIsTheOneTheBrokerGives and
        TestAnAgentsNamedRunIsRefusedAsTheBrokerRefusesIt): a case one side answers otherwise fails there or here"""
        self.assertGreaterEqual(len(CASES["cases"]), 8)
        for case in CASES["cases"]:
            with self.subTest(case["case"]):
                self.check(case)


class AScopedTokenKeepsItsDevicesRuns(unittest.TestCase):
    """the token's own rule (own_runs, only_my_runs): a run is one of its device's when the run's record names that device"""

    def setUp(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"XDG_STATE_HOME": str(root)}))
        self.enterContext(patch.object(AUTH, "SPOOL", root / "spool"))
        self.enterContext(patch.object(AUTH, "CONF", root / "conf"))
        # the session record of r-new names another device: the device's last session is r-old, an older run
        self.box = Box(root, ["r-new", "r-old", "r-other"], "r-new", "d2")
        made_on = {"r-new": "d9", "r-old": "d2", "r-other": "d9"}
        self.enterContext(
            patch.object(
                AUTH,
                "run_device",
                side_effect=lambda p: made_on.get(Path(str(p)).name, False),
            )
        )

        def resolve(
            rec: object, cmd: list[str], *_: object, **__: object
        ) -> tuple[int, bytes, bytes]:
            name = cmd[cmd.index("show") + 1]
            if name.startswith("r-gone"):  # no such run on the account
                return 1, json.dumps({"ok": False, "error": "not-found"}).encode(), b""
            found = "r-old" if name == "last" else name  # the CLI's last run of d2
            return (
                0,
                json.dumps({"ok": True, "path": str(self.box.runs / found)}).encode(),
                b"",
            )

        self.enterContext(patch.object(AUTH, "run_cli", side_effect=resolve))
        token = {
            "scopes": ["drive"],
            "devices": ["d2"],
            "name": "scoped",
            "hash": "d" * 64,
        }
        self.broker = RUN.Broker(
            self.box, run_id="r-token", device="d2", journal=False, token_policy=token
        )

    def call(self, path: str, options: dict[str, Any]) -> dict[str, Any]:
        return self.broker.handle(
            {"op": "device", "args": {"path": path, "options": options}}
        )

    def test_a_named_run_of_its_device_is_read_and_the_last_is_its_devices(
        self,
    ) -> None:
        for options in ({"name": "r-old"}, {}):
            with self.subTest(options=options):
                reply = self.call("run.show", options)
                self.assertEqual(
                    (reply["ok"], reply.get("run")), (True, "r-old"), reply
                )
                self.assertEqual(self.box.calls[-1][-3:], ["run", "show", "r-old"])
        refused = self.call("run.show", {"name": "r-other"})
        self.assertFalse(refused["ok"], refused)
        self.assertNotEqual(self.box.calls[-1][-1], "r-other")

    def test_another_devices_run_and_a_missing_one_get_one_answer_no_sooner(
        self,
    ) -> None:
        # whether a run name exists on another device of the account is not told by the reply, nor by when it comes
        self.enterContext(patch.object(AUTH, "RUN_REFUSAL_STEP_S", 0.2))
        replies = {}
        for name in ("r-other", "r-gone1"):
            t0 = time.monotonic()
            reply = self.call("run.show", {"name": name})
            self.assertGreaterEqual(time.monotonic() - t0, 0.2, name)
            self.assertFalse(reply["ok"], reply)
            replies[name] = {
                k: v
                for k, v in json.loads(json.dumps(reply).replace(name, "NAME")).items()
                if k not in ("failure_id", "run_elapsed_ms", "call_ms")
            }
        self.assertEqual(replies["r-other"], replies["r-gone1"])
        self.assertEqual(replies["r-other"].get("status", 404), 404)

    def test_a_lookup_slower_than_one_step_is_answered_at_the_next_step(
        self,
    ) -> None:
        # a slow `run show` of either kind is padded to the next whole step, not answered as soon as it returns; on a clock of
        # the test's own, so a loaded machine cannot move the answer
        clock = FakeClock()
        self.enterContext(patch.object(AUTH, "time", clock))
        self.enterContext(patch.object(AUTH, "RUN_REFUSAL_STEP_S", 0.2))
        # setUp's stand-in
        resolve = cast("Callable[..., tuple[int, bytes, bytes]]", AUTH.run_cli)
        lookup = [0.0]

        def slow(*a: object, **k: object) -> tuple[int, bytes, bytes]:
            clock.sleep(lookup[0])
            return resolve(*a, **k)

        self.enterContext(patch.object(AUTH, "run_cli", side_effect=slow))
        for spent, answered in ((0.05, 0.2), (0.25, 0.4), (0.45, 0.6), (0.4, 0.4)):
            for name in ("r-other", "r-gone2"):
                with self.subTest(spent=spent, name=name):
                    lookup[0] = spent
                    t0 = clock.monotonic()
                    reply = self.call("run.show", {"name": name})
                    self.assertFalse(reply["ok"], reply)
                    self.assertAlmostEqual(clock.monotonic() - t0, answered, places=6)

    def test_its_run_list_is_its_devices_runs(self) -> None:
        listed = self.call("run.list", {})
        self.assertEqual(self.box.calls[-1][-3:], ["run", "--limit=200", "list"])
        self.assertEqual([row["run"] for row in listed["runs"]], ["r-old"], listed)


if __name__ == "__main__":
    unittest.main()
