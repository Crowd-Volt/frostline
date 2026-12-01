"""`_test-step` is the core's own step behind the Go `frostline test` verb (service/verbs/lifecycle/test.go): nobody types it,
whoever they are; its `check` phase is the device gate and answers without reading its argv; a member never runs it directly.

Run: cd canon/stack/tools && python3 -m unittest tests.test_test_step"""

import json
import os
import re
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


class TheHeadlessStageIsVisibleToTheGuardedTree(unittest.TestCase):
    """the guarded worker and the test it starts read the staged products and write the JUnit file there: a stage under
    one of the namespace guard's hidden folders (STATE/core-io, where `test` stages) is empty in the tree"""

    def test_the_cores_headless_stage_is_not_hidden(self) -> None:
        import frostline_nsguard as guard

        main = TOOLS.parents[1] / "go" / "adapters" / "workspace" / "workspace.go"
        if not main.is_file():
            self.skipTest("an installed kit carries no Go source")
        named = re.findall(
            r'headlessRoot\(\) string \{ return filepath\.Join\(s\.State, "([^"]+)"\) \}',
            main.read_text(),
        )
        self.assertEqual(len(named), 1, named)
        hidden = {
            parts[0]
            for _, base, parts, _ in guard.hide_list(1000, "/home/x", "/state")
            if base == "/state"
        }
        self.assertIn("core-io", hidden)
        self.assertNotIn(named[0], hidden)


class TheHeadlessStepCatchesWhatTheWorkerPrints(unittest.TestCase):
    """the worker is handed the process's real stdout and stderr: the step takes both there, scrubs them and leaves them as
    files in the core's folder, so nothing the test prints shares the step's answer line"""

    def test_what_the_worker_writes_is_scrubbed_into_the_cores_folder(self) -> None:
        import frostline_exec
        import frostline_scrub

        def dispatch(argv: list[str], host: object) -> int:
            self.assertEqual(argv, ["--headless", "/x.xctest"])
            os.write(
                1, b"Test Case hunter2 passed\n" * 90000
            )  # more than the 1 MiB a step's stdout is kept to
            os.write(2, b"worker says hunter2\n")
            return 3

        scrub = lambda raw, secrets, **_: raw.replace(b"hunter2", b"[secret]")  # noqa: E731
        with (
            tempfile.TemporaryDirectory() as said,
            mock.patch.object(frostline_exec, "test_dispatch", dispatch),
            mock.patch.object(
                frostline_scrub, "gather_secrets", return_value=["hunter2"]
            ),
            mock.patch.object(frostline_scrub, "scrub_bytes", scrub),
        ):
            got = lifecycle._headless_step(
                ["--headless", f"--said-dir={said}", "/x.xctest"], mock.Mock()
            )
            self.assertEqual(got, {"exit": 3})
            self.assertEqual(
                Path(said, "headless.stderr").read_text(), "worker says [secret]\n"
            )
            out = Path(said, "headless.stdout").read_text()
            self.assertEqual(out, "Test Case [secret] passed\n" * 90000)


class OnlyTheEndOfAVerboseRunIsHeld(unittest.TestCase):
    """a test that prints without end fills nothing: the step holds each stream's end, scrubbed with a margin before the
    cut, so a secret lying across it does not come back in part"""

    def test_the_end_is_kept_and_a_secret_across_the_cut_is_gone(self) -> None:
        import frostline_exec
        import frostline_scrub

        def dispatch(argv: list[str], host: object) -> int:
            os.write(1, b"x" * 5000 + b"hunter2" + b"y" * 996)
            return 0

        scrub = lambda raw, secrets, **_: raw.replace(b"hunter2", b"[secret]")  # noqa: E731
        with (
            tempfile.TemporaryDirectory() as said,
            mock.patch.object(lifecycle, "HEADLESS_SAID_BYTES", 1000),
            mock.patch.object(frostline_exec, "test_dispatch", dispatch),
            mock.patch.object(frostline_scrub, "gather_secrets", return_value=[]),
            mock.patch.object(frostline_scrub, "scrub_bytes", scrub),
        ):
            lifecycle._headless_step(
                ["--headless", f"--said-dir={said}", "/x.xctest"], mock.Mock()
            )
            out = Path(said, "headless.stdout").read_bytes()
        self.assertEqual(out, b"ret]" + b"y" * 996)

    def test_a_scrub_that_shortens_the_text_never_brings_the_cut_back(self) -> None:
        """the window starts inside a secret and the scrub removes most of it: the part before the cut still goes"""
        import frostline_exec
        import frostline_scrub

        window = 1000 + (1 << 16)

        def dispatch(argv: list[str], host: object) -> int:
            os.write(1, b"a" * 100 + b"hunter2" + b"Z" * (window - 504) + b"y" * 500)
            return 0

        def scrub(raw: bytes, secrets: object, **_: object) -> bytes:
            return raw.replace(b"hunter2", b"[secret]").replace(b"Z", b"")

        with (
            tempfile.TemporaryDirectory() as said,
            mock.patch.object(lifecycle, "HEADLESS_SAID_BYTES", 1000),
            mock.patch.object(frostline_exec, "test_dispatch", dispatch),
            mock.patch.object(frostline_scrub, "gather_secrets", return_value=[]),
            mock.patch.object(frostline_scrub, "scrub_bytes", scrub),
        ):
            lifecycle._headless_step(
                ["--headless", f"--said-dir={said}", "/x.xctest"], mock.Mock()
            )
            out = Path(said, "headless.stdout").read_bytes()
        self.assertNotIn(b"ter2", out)


if __name__ == "__main__":
    unittest.main()
