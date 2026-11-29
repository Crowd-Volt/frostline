"""REVIEW-1787 B1 for `up` and `relaunch`: `_up-step` and `_relaunch-step` are the core's own steps. Nobody can run them, whoever
they are, except that `_up-step run` is also the runtime's own launches (children started with the gate variable), and what a
step does is bounded by the store and the caller it runs as, never by a word the caller chose.

Run: cd canon/stack/tools && python3 -m unittest tests.test_up_steps_core_only"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
import frostline_users as USERS  # noqa: E402


def _cli(*argv: str, state: str, **extra: str) -> subprocess.CompletedProcess[str]:
    env = {
        k: v for k, v in os.environ.items() if not k.startswith(("SUDO_", "FROSTLINE_"))
    }
    env.update(FROSTLINE_HOME=str(TOOLS.parent), FROSTLINE_STATE=state, **extra)
    return subprocess.run(
        [sys.executable, "-B", str(TOOLS / "frostline.py"), *argv],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )


class NobodyRunsTheSteps(unittest.TestCase):
    def test_a_member_may_not_type_either_step(self) -> None:
        with mock.patch.object(USERS, "is_admin", return_value=False):
            for step in ("_up-step", "_relaunch-step", "_warm-app"):
                self.assertIsNotNone(USERS.hidden_check(step, "alice"), step)
                self.assertNotIn(step, USERS.MEMBER_HIDDEN)

    def test_the_cli_refuses_each_phase_without_the_cores_marker(self) -> None:
        with tempfile.TemporaryDirectory() as state:
            for argv, name in (
                (["_up-step", "check", "--argv", "[]"], "_up-step"),
                (["_up-step", "launch", "--argv", '["Demo"]'], "_up-step"),
                (["_up-step", "finish", "--argv", "[]", "--carry", "{}"], "_up-step"),
                (["--device", "d1", "_up-step", "launch", "--argv", "[]"], "_up-step"),
                (["_up-step", "run", "--argv", '["Demo"]'], "_up-step"),
                (["_relaunch-step", "--argv", "[]"], "_relaunch-step"),
                (["_warm-app", "--app", "/etc", "--name", "x"], "_warm-app"),
                (
                    ["--device", "d1", "_warm-app", "--app", "/etc", "--name", "x"],
                    "_warm-app",
                ),
                (
                    ["--device", "d1", "_relaunch-step", "--argv", '["--clear-state"]'],
                    "_relaunch-step",
                ),
            ):
                with self.subTest(argv=argv):
                    out = _cli(*argv, state=state)
                    self.assertNotEqual(out.returncode, 0, out.stdout)
                    answer = json.loads(out.stdout.strip().splitlines()[-1])
                    self.assertEqual(
                        (answer["error"], answer["message"]),
                        ("usage", f"unknown command {name}"),
                    )

    def test_a_marker_in_a_callers_argument_or_the_gate_variable_does_not_open_the_launch_phases(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as state:
            for phase in ("check", "launch", "finish"):
                out = _cli(
                    "_up-step",
                    phase,
                    "--argv",
                    "[]",
                    state=state,
                    FROSTLINE_GATED="alice",
                )
                self.assertIn("unknown command _up-step", out.stdout, phase)
            out = _cli(
                "_relaunch-step", "--argv", "[]", state=state, FROSTLINE_GATED="alice"
            )
            self.assertIn("unknown command _relaunch-step", out.stdout)
            out = _cli(
                "_warm-app",
                "--app",
                "/x.app",
                "--name",
                "x",
                state=state,
                FROSTLINE_GATED="alice",
            )
            self.assertIn("unknown command _warm-app", out.stdout)

    def test_the_marker_opens_the_step_past_the_check(self) -> None:
        with tempfile.TemporaryDirectory() as state:
            out = _cli(
                "_up-step",
                "bogus",
                "--argv",
                "[]",
                state=state,
                FROSTLINE_CORE_STEP="1",
            )
            self.assertNotIn(
                "unknown command _up-step", out.stdout + out.stderr
            )  # the parser says what is wrong
            out = _cli(
                "_up-step",
                "run",
                "--argv",
                '["--app", "/nonexistent.app"]',
                state=state,
                FROSTLINE_GATED="runtime",
            )
            self.assertNotIn(
                "unknown command _up-step", out.stdout + out.stderr
            )  # the runtime's own launch is let through

    def test_a_solo_handed_to_a_launch_step_is_refused_as_a_fault_of_the_core(
        self,
    ) -> None:
        # REVIEW-1799b N1: the core names no whole-box session to a launch step, so one that arrives is its bug and is said loudly
        marker, gate = {"FROSTLINE_CORE_STEP": "1"}, {"FROSTLINE_GATED": "runtime"}
        for argv, name, extra in (
            (["--solo", "_up-step", "check", "--argv", "[]"], "_up-step", marker),
            (["--solo", "_up-step", "launch", "--argv", '["x"]'], "_up-step", marker),
            (["_up-step", "--solo", "launch", "--argv", '["x"]'], "_up-step", marker),
            (
                ["--solo", "_up-step", "finish", "--argv", "[]", "--carry", "{}"],
                "_up-step",
                marker,
            ),
            (["--solo", "_up-step", "run", "--argv", '["x"]'], "_up-step", gate),
            (["--solo", "_relaunch-step", "--argv", "[]"], "_relaunch-step", marker),
            # a --device before it: the word after --device is its value, not the verb
            (
                ["--device", "d1", "--solo", "_up-step", "launch", "--argv", '["x"]'],
                "_up-step",
                marker,
            ),
        ):
            with self.subTest(argv=argv), tempfile.TemporaryDirectory() as state:
                out = _cli(*argv, state=state, **extra)
                answer = json.loads(out.stdout.strip().splitlines()[-1])
                self.assertEqual(
                    (out.returncode, answer["cmd"], answer["error"]),
                    (22, name, "internal"),
                    out.stdout + out.stderr,
                )
                self.assertIn("--solo", answer["message"])
                self.assertEqual(
                    list(Path(state).rglob("*session*.json")),
                    [],
                    "a session was started",
                )


if __name__ == "__main__":
    unittest.main()
