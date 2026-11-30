"""`_test-step` is the core's own step behind the Go `frostline test` verb (service/verbs/lifecycle/test.go): nobody types it,
whoever they are; its `check` phase is the device gate and answers without reading its argv; a member never runs it directly.

Run: cd canon/stack/tools && python3 -m unittest tests.test_test_step"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
import frostline_users as USERS  # noqa: E402
from frostline_commands import lifecycle  # noqa: E402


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


class TheStepIsTheCoresOwn(unittest.TestCase):
    def test_the_cli_refuses_each_phase_without_the_cores_marker(self) -> None:
        with tempfile.TemporaryDirectory() as state:
            for argv in (
                ["_test-step", "check", "--argv", "[]"],
                ["_test-step", "list", "--argv", '["/x/run.xctestrun"]'],
                ["_test-step", "run", "--argv", '["/x", "--xctestrun", "/x/a"]'],
                ["_test-step", "headless", "--argv", '["--headless", "/x.xctest"]'],
                ["--device", "d1", "_test-step", "run", "--argv", "[]"],
            ):
                with self.subTest(argv=argv):
                    out = _cli(*argv, state=state)
                    self.assertNotEqual(out.returncode, 0, out.stdout)
                    answer = json.loads(out.stdout.strip().splitlines()[-1])
                    self.assertEqual(
                        (answer["error"], answer["message"]),
                        ("usage", "unknown command _test-step"),
                    )

    def test_a_gate_variable_does_not_open_any_phase(self) -> None:
        with tempfile.TemporaryDirectory() as state:
            for phase in ("check", "list", "run", "headless"):
                for gate in ("alice", "runtime"):
                    with self.subTest(phase=phase, gate=gate):
                        out = _cli(
                            "_test-step",
                            phase,
                            "--argv",
                            "[]",
                            state=state,
                            FROSTLINE_GATED=gate,
                        )
                        self.assertIn("unknown command _test-step", out.stdout)

    def test_the_marker_opens_the_step_and_check_never_reads_its_argv(self) -> None:
        with tempfile.TemporaryDirectory() as state:
            out = _cli(
                "_test-step",
                "check",
                "--argv",
                "this is not json",
                state=state,
                FROSTLINE_CORE_STEP="1",
            )
            self.assertNotIn("unknown command _test-step", out.stdout + out.stderr)
            self.assertNotIn("JSONDecodeError", out.stdout + out.stderr)
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)

    def test_check_returns_nothing_without_parsing_argv(self) -> None:
        # nothing of the host is touched either: the phase is the gate the Go verb asks before it stages anything
        self.assertEqual(
            lifecycle.test_step(
                Namespace(phase="check", argv="{not json"), mock.Mock(spec=[])
            ),
            {},
        )


class MembersNeverRunItDirectly(unittest.TestCase):
    def test_a_member_may_not_type_it(self) -> None:
        with mock.patch.object(USERS, "is_admin", return_value=False):
            self.assertIsNotNone(USERS.hidden_check("_test-step", "alice"))
        self.assertNotIn("_test-step", USERS.MEMBER_HIDDEN)

    def test_an_admin_and_a_single_user_box_are_not_refused_here(self) -> None:
        with mock.patch.object(USERS, "is_admin", return_value=True):
            self.assertIsNone(USERS.hidden_check("_test-step", "root"))
        self.assertIsNone(USERS.hidden_check("_test-step", None))


class TheHeadlessStepCatchesTheWorkersOwnStderr(unittest.TestCase):
    """the worker is handed the process's real stderr (fd 2): the step takes it there, scrubs it and answers with it"""

    def test_what_the_worker_writes_to_fd_2_is_the_answer_and_scrubbed(self) -> None:
        import frostline_exec
        import frostline_scrub

        def dispatch(argv: list[str], host: object) -> int:
            os.write(2, b"worker says hunter2\n")
            self.assertTrue(sys.stderr.fileno() == 2)
            return 3

        scrub = lambda raw, secrets, **_: raw.replace(b"hunter2", b"[secret]")  # noqa: E731
        with (
            mock.patch.object(frostline_exec, "test_dispatch", dispatch),
            mock.patch.object(
                frostline_scrub, "gather_secrets", return_value=["hunter2"]
            ),
            mock.patch.object(frostline_scrub, "scrub_bytes", scrub),
        ):
            got = lifecycle._headless_step(["--headless", "/x.xctest"], mock.Mock())
        self.assertEqual(got, {"exit": 3, "stderr": "worker says [secret]\n"})


if __name__ == "__main__":
    unittest.main()
