"""REVIEW-1787 B1 (the reviewer's probes, now regression tests): the runtime's requests are the core's own; nobody can run them. The
stop's own requests (`_runtime down`) are gone since L5: a stop asks the runtime nothing.

Run: cd canon/stack/tools && python3 -m unittest tests.test_review1787_runtime_core_only"""

import argparse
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
sys.path.insert(0, str(TOOLS / "tests"))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))


def _cli(
    *argv: str, step: bool, state: str, request: dict | None = None
) -> subprocess.CompletedProcess[str]:
    env = {
        k: v for k, v in os.environ.items() if not k.startswith(("SUDO_", "FROSTLINE_"))
    }
    env.update(FROSTLINE_HOME=str(TOOLS.parent), FROSTLINE_STATE=state)
    if step:
        env["FROSTLINE_CORE_STEP"] = "1"
    return subprocess.run(
        [sys.executable, "-B", str(TOOLS / "frostline.py"), *argv],
        input=json.dumps(request) if request is not None else "",
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )


def _stop(method: str, **spec: object) -> dict:
    return {"v": 1, "method": method, "spec": spec}


class NobodyRunsTheStep(unittest.TestCase):
    def test_the_cli_refuses_it_without_the_cores_marker_whoever_calls(self) -> None:
        with tempfile.TemporaryDirectory() as state:
            for argv, request in (
                (
                    ["--device", "d1", "_runtime", "up"],
                    _stop("boot.admit", words=["Demo"]),
                ),
            ):
                out = _cli(*argv, step=False, state=state, request=request)
                self.assertEqual(out.returncode, 2, (argv, out.stdout, out.stderr))
                answer = json.loads(out.stdout.strip().splitlines()[-1])
                self.assertEqual(
                    (answer["error"], answer["message"]),
                    ("usage", "unknown command _runtime"),
                    argv,
                )

    def test_the_entry_point_itself_refuses_when_the_marker_was_not_there(self) -> None:
        import io

        import frostline_core as core

        with (
            mock.patch.object(core, "CORE_STEP", False),
            mock.patch.object(
                sys,
                "stdin",
                io.StringIO(json.dumps(_stop("boot.admit", words=["Demo"]))),
            ),
            self.assertRaises(core.Fail) as raised,
        ):
            core.cmd_runtime(argparse.Namespace(serves="up"))
        self.assertEqual(raised.exception.kind, "usage")

    def test_the_marker_is_not_passed_on_to_what_the_step_starts(self) -> None:
        with tempfile.TemporaryDirectory() as state:
            out = _cli("--device", "d1", "_runtime", "bogus", step=True, state=state)
        self.assertNotEqual(
            out.returncode, 0
        )  # past the marker check: the parser says what is wrong, not "unknown command"
        self.assertNotIn("unknown command _runtime", out.stdout + out.stderr)


if __name__ == "__main__":
    unittest.main()
