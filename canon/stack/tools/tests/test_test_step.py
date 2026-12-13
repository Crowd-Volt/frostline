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


class TheDeviceStageIsVisibleToTheGuardedTree(unittest.TestCase):
    """the guarded worker, a hosted test's device and the test they start read the staged products and --same-path copies
    there: a stage under one of the namespace guard's hidden folders (STATE/core-io) is empty in the tree"""

    def test_the_cores_device_stage_is_not_hidden(self) -> None:
        import frostline_nsguard as guard

        main = TOOLS.parents[1] / "go" / "adapters" / "workspace" / "workspace.go"
        if not main.is_file():
            self.skipTest("an installed kit carries no Go source")
        named = re.findall(
            r'deviceRoot\(\) string \{ return filepath\.Join\(s\.State, "([^"]+)"\) \}',
            main.read_text(),
        )
        self.assertEqual(len(named), 1, named)
        hidden = {
            parts[0]
            for _, base, parts, _ in guard.hide_list(1000, "/home/x", "/state")
            if base == "/state"
        }
        self.assertNotIn(
            named[0], hidden | {"core-io"}
        )  # core-io is masked by the unit's supervisor
        # a call run in an up device's tree is staged in that device's own folder, which the tree sees
        own = re.findall(
            r"ownFolderRE = regexp\.MustCompile\(`([^`]+)`\)", main.read_text()
        )
        self.assertEqual(len(own), 1, own)
        self.assertFalse(
            [name for name in hidden if re.fullmatch(own[0], name)], hidden
        )


class TheTreeIsTheDeviceTheCallRunsOn(unittest.TestCase):
    """`--tree` first in a headless or spawn step's words: the device the call's route picks (and, for a headless test's
    --up, starts), named by its prefix, before the call; with none, what the route says and its exit"""

    def tree(
        self, phase: str, words: list[str], session: object
    ) -> tuple[dict[str, object], list[object]]:
        import frostline_exec
        import frostline_scrub

        asked: list[object] = []

        def device_session(fl: object, up: object) -> object:
            asked.append(up)
            if isinstance(session, Exception):
                raise session
            return session

        with (
            mock.patch.object(frostline_exec, "device_session", device_session),
            mock.patch.object(
                frostline_scrub, "gather_secrets", return_value=["hunter2"]
            ),
        ):
            got = lifecycle.test_step(
                Namespace(phase=phase, argv=json.dumps(["--tree", *words])), mock.Mock()
            )
        return got, asked

    def test_a_headless_test_names_its_device_and_its_up_starts_one(self) -> None:
        got, asked = self.tree(
            "headless",
            ["--headless", "--up=settings", "/p/Demo.xctest"],
            {"prefix": "/s/dn-0123abcd/p"},
        )
        self.assertEqual((got, asked), ({"prefix": "/s/dn-0123abcd/p"}, ["settings"]))
        got, asked = self.tree("spawn", [], {"prefix": "/s/dn-0123abcd/p"})
        self.assertEqual((got, asked), ({"prefix": "/s/dn-0123abcd/p"}, [None]))

    def test_with_no_device_the_answer_is_what_the_route_says(self) -> None:
        import frostline_exec

        gone = frostline_exec.ExecError(
            frostline_exec.EXIT_EXEC, "no device is up (device hunter2)"
        )
        got, _ = self.tree("headless", ["--headless", "/p/Demo.xctest"], gone)
        self.assertEqual(
            got,
            {
                "exit": frostline_exec.EXIT_EXEC,
                "said": "frostline test: no device is up (device <redacted>)\n",
            },
        )
        got, _ = self.tree("spawn", [], gone)
        self.assertTrue(
            str(got["said"]).startswith("frostline device spawn: no device is up"), got
        )


class TheHeadlessStepCatchesWhatTheWorkerPrints(unittest.TestCase):
    """the worker is handed the process's real stdout and stderr: the step takes both there, scrubs them and leaves them as
    files in the core's folder, so nothing the test prints shares the step's answer line"""

    def test_the_tools_words_after_the_dashes_name_nothing_of_the_cores(self) -> None:
        import frostline_scrub

        seen: list[list[str]] = []

        def run_it(argv: list[str], _: object) -> int:
            seen.append(argv)
            return 0

        with (
            tempfile.TemporaryDirectory() as said,
            tempfile.TemporaryDirectory() as other,
            mock.patch.object(frostline_scrub, "gather_secrets", return_value=[]),
        ):
            tool = ["--", "/t", f"--said-dir={other}", f"--junit={other}/j"]
            lifecycle._headless_step([f"--said-dir={said}", *tool], mock.Mock(), run_it)
            self.assertEqual(seen, [tool])
            self.assertEqual(os.listdir(other), [])
            self.assertEqual(
                sorted(os.listdir(said)), ["headless.stderr", "headless.stdout"]
            )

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
                ["--headless", f"--said-dir={said}", "/x.xctest"],
                mock.Mock(),
                frostline_exec.test_dispatch,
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
                ["--headless", f"--said-dir={said}", "/x.xctest"],
                mock.Mock(),
                frostline_exec.test_dispatch,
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
                ["--headless", f"--said-dir={said}", "/x.xctest"],
                mock.Mock(),
                frostline_exec.test_dispatch,
            )
            out = Path(said, "headless.stdout").read_bytes()
        self.assertNotIn(b"ter2", out)


class ACutStdoutIsNoSuccessOfASpawn(unittest.TestCase):
    def test_spawn_fails_and_says_so_where_a_test_run_keeps_its_exit(self) -> None:
        import frostline_scrub

        def dispatch(argv: list[str], host: object) -> int:
            os.write(1, b"x" * 1001)
            return 0

        for whole, code in ((True, 125), (False, 0)):
            with (
                tempfile.TemporaryDirectory() as said,
                mock.patch.object(lifecycle, "HEADLESS_SAID_BYTES", 1000),
                mock.patch.object(frostline_scrub, "gather_secrets", return_value=[]),
            ):
                got = lifecycle._headless_step(
                    [f"--said-dir={said}"], mock.Mock(), dispatch, whole=whole
                )
                note = Path(said, "headless.stderr").read_bytes()
            self.assertEqual((got, b"only its end" in note), ({"exit": code}, whole))

    def test_a_redaction_that_grows_stdout_past_the_cap_is_no_success_either(
        self,
    ) -> None:
        import frostline_scrub

        def dispatch(argv: list[str], host: object) -> int:
            os.write(1, b"s" * 600)
            return 0

        with (
            tempfile.TemporaryDirectory() as said,
            mock.patch.object(lifecycle, "HEADLESS_SAID_BYTES", 1000),
            mock.patch.object(frostline_scrub, "gather_secrets", return_value=[]),
            mock.patch.object(
                frostline_scrub,
                "scrub_bytes",
                lambda raw, *a, **k: raw.replace(b"s", b"[s]"),
            ),
        ):
            got = lifecycle._headless_step(
                [f"--said-dir={said}"], mock.Mock(), dispatch, whole=True
            )
        self.assertEqual(got, {"exit": 125})


if __name__ == "__main__":
    unittest.main()
