"""The core's own steps are the catalog's: every verb declaring core_role "step" is refused to a caller who types it, and the
sets the CLI's shared-box rules use are functions of the manifest.

Run: cd canon/stack/tools && python3 -m unittest tests.test_core_steps_catalog"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
import frostline_users as USERS  # noqa: E402

VERBS = json.loads((TOOLS / "verbs.json").read_text())["verbs"]


def _minimal_words(step: str) -> list[str]:
    """the words the step's parser needs to get as far as the core-only check: every required argument, with a value"""
    grammar = json.loads((TOOLS / "verbs" / f"{step}.json").read_text())["grammar"]
    words: list[str] = []
    for arg in grammar["arguments"]:
        if not arg["required"] or arg["action"] == "help":
            continue
        value = (
            arg["choices"][0]
            if arg["choices"]
            else "1"
            if arg["type"] == "int"
            else "x"
        )
        words += [arg["flags"][0], str(value)] if arg["flags"] else [str(value)]
    return words


def _cli(*argv: str, state: str) -> subprocess.CompletedProcess[str]:
    env = {
        k: v for k, v in os.environ.items() if not k.startswith(("SUDO_", "FROSTLINE_"))
    }
    env.update(FROSTLINE_HOME=str(TOOLS.parent), FROSTLINE_STATE=state)
    return subprocess.run(
        [sys.executable, "-B", str(TOOLS / "frostline.py"), *argv],
        input="",
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )


class CoreStepsAreTheCatalogs(unittest.TestCase):
    def test_the_steps_are_exactly_the_declared_ones(self) -> None:
        declared = {n for n, row in VERBS.items() if row.get("core_role") == "step"}
        self.assertEqual(set(USERS.CORE_STEPS), declared)
        self.assertIn("_record-capture", declared)
        self.assertIn("_runtime", declared)

    def test_a_typed_step_is_an_unknown_command_whoever_types_it(self) -> None:
        with tempfile.TemporaryDirectory() as state:
            for step in sorted(USERS.CORE_STEPS):
                with self.subTest(step=step):
                    out = _cli(step, *_minimal_words(step), state=state)
                    self.assertNotEqual(out.returncode, 0, out.stdout)
                    answer = json.loads(out.stdout.strip().splitlines()[-1])
                    self.assertEqual(
                        answer.get("message"), "unknown command " + step, out.stdout
                    )

    def test_a_step_is_never_a_command_a_member_may_type(self) -> None:
        for step in USERS.CORE_STEPS:
            self.assertNotIn(step, USERS.MEMBER_HIDDEN)
            self.assertEqual(VERBS[step]["guard"]["shared_box"], "runtime/admin", step)

    def test_the_shared_box_sets_are_the_manifests(self) -> None:
        for name, row in VERBS.items():
            if " " in name:
                continue
            hidden = row["guard"]["shared_box"] == "runtime/admin"
            self.assertEqual(
                (name.startswith("_") and name not in USERS.MEMBER_HIDDEN)
                or name in USERS.INTERNAL,
                hidden,
                name,
            )
            self.assertEqual(
                name in USERS.NO_DEVICE, row["guard"]["device_gate"] == "exempt", name
            )

    def test_the_members_underscore_verbs_are_the_ones_the_go_service_allows(
        self,
    ) -> None:
        self.assertEqual(
            set(USERS.MEMBER_HIDDEN),
            {
                "_blob",
                "_enroll",
                "_evidence",
                "_forward-agent",
                "_forward-ended",
                "_read-run",
                "_scrub",
                "_shot",
            },
        )


if __name__ == "__main__":
    unittest.main()
