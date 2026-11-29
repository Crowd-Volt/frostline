"""The agent skill's Code Mode text against the real surface (the DJ team's skill gaps, 11-29): the example check runs and
ends in an assertion, the shell-to-script table names real verbs and real methods, and teammate setup is `help team`."""

import json
import re
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import codemode_bridge as bridge  # noqa: E402
import frostline_run as RUN  # noqa: E402

SKILL = (HERE.parents[2] / "docs/agent/SKILL.md").read_text(encoding="utf-8")
METHODS = RUN.CODE.methods()


def section(title: str) -> str:
    return SKILL.split(f"## {title}\n", 1)[1].split("\n## ", 1)[0]


class SavedCheck(unittest.TestCase):
    check = re.findall(r"```ts\n(.*?)```", section("A saved check"), re.S)

    def test_there_is_one_short_check_ending_in_an_assertion(self) -> None:
        self.assertEqual(len(self.check), 1)
        lines = [line for line in self.check[0].splitlines() if line.strip()]
        self.assertLessEqual(len(lines), 12)
        self.assertTrue(lines[-1].startswith("d.expect("), lines[-1])

    @unittest.skipUnless(bridge.NODE, "node runs the guest prelude here")
    def test_the_check_runs_as_written(self) -> None:
        seen: list[list[str]] = []

        def device(argv: list[str], run_id: str, **_: object) -> dict:
            verb = argv[3:]
            seen.append(verb)
            if verb[0] == "look":
                return {
                    "ok": True,
                    "cmd": "look",
                    "verdict": "ok",
                    "rows": [],
                    "labels": [
                        {"label": "Enter the code", "role": "text", "x": 20, "y": 90}
                    ],
                }
            return {"ok": True, "cmd": verb[0]}

        code, out, _ = bridge.run_guest(self.check[0], device)
        self.assertEqual(code, 0, out)
        self.assertIn("code screen after", out)
        self.assertEqual(
            [verb[0] for verb in seen],
            ["tap-label", "type", "key", "look", "expect"],
            seen,
        )
        self.assertIn("Enter the code", " ".join(seen[-1]))
        self.assertIn("Phone number", " ".join(seen[-1]))


class ShellToScript(unittest.TestCase):
    rows = [
        line
        for line in SKILL.split(
            "| Shell (after `frostline`) | Script |\n|---|---|\n", 1
        )[1]
        .split("\n\n", 1)[0]
        .splitlines()
        if line.startswith("|")
    ]

    def test_the_verbs_the_agent_missed_are_in_the_table(self) -> None:
        text = "\n".join(self.rows)
        for shell, script in (
            ("back", 'd.tap("Go back")'),
            ("wait-stable", "d.wait({still: true})"),
            ("tap-label", "d.tap("),
            ("screenshot", "d.look({image: true})"),
            ("open-url", "d.device.openUrl("),
        ):
            with self.subTest(shell=shell):
                self.assertTrue(
                    any(
                        shell in row.split("|")[1] and script in row.split("|")[2]
                        for row in self.rows
                    ),
                    text,
                )

    def test_every_row_names_real_shell_verbs_and_script_methods(self) -> None:
        verbs = set(json.loads((HERE.parent / "verbs.json").read_text())["verbs"])
        for row in self.rows:
            shell, script = row.split("|")[1:3]
            for command in re.findall(r"`([^`]+)`", shell):
                with self.subTest(command=command):
                    self.assertIn(command.split()[0], verbs)
            calls = re.findall(r"\bd\.([A-Za-z]+(?:\.[A-Za-z]+)?)\(", script)
            self.assertTrue(calls, row)
            for call in calls:
                with self.subTest(call=call):
                    self.assertIn(call, METHODS)

    def test_the_skill_never_names_a_method_the_surface_does_not_have(self) -> None:
        namespaces = set(RUN.CODE.surface()["namespaces"])
        for found in re.findall(r"(?<![\w.])d\.([A-Za-z]+(?:\.[A-Za-z]+)?)", SKILL):
            if found == "on" or found in namespaces:
                continue
            with self.subTest(method=found):
                self.assertIn(found, METHODS)


class OtherGaps(unittest.TestCase):
    def test_another_device_is_started_by_name(self) -> None:
        model = section("The model")
        for words in (
            'd.on("b")',
            'd.on({name: "b"})',
            "the name of a device you started",
        ):
            self.assertIn(words, model)
        declared = RUN.typescript_declaration()
        self.assertIn("on(name: string): FrostlineDevice;", declared)
        self.assertIn('d.on("b") and d.on({name: "b"}) are the same', declared)

    def test_react_native_cells(self) -> None:
        text = section("State, network, React Native")
        for words in (
            "no label of their own",
            "d.tap(x, y)",
            "`[x, y, w, h]`",
            "frostline ui-tree --all --json",
            "no-break spaces",
        ):
            self.assertIn(words, text)

    def test_teammate_setup_is_a_help_topic_the_skill_points_to(self) -> None:
        self.assertNotIn("## Teammate setup", SKILL)
        self.assertEqual(SKILL.count("frostline help team"), 1)
        for moved in (
            "flinv3",
            "token create",
            "--core-key",
            "team add",
            "mcp install",
        ):
            self.assertNotIn(moved, SKILL)

    def test_one_script_timeout_everywhere(self) -> None:
        """the DJ team, 11-29: 300 s in the skill, 60 s in `run --help`"""
        from frostline_commands.specs import RunArgs

        default, ceiling = int(RUN.DEFAULT_TIMEOUT_S), int(RUN.MAX_TIMEOUT_S)
        self.assertEqual(RunArgs().timeout, RUN.DEFAULT_TIMEOUT_S)
        run = json.loads((HERE.parent / "verbs/run.json").read_text())["grammar"]
        option = next(a for a in run["arguments"] if a["flags"] == ["--timeout"])
        self.assertEqual(option["default"], RUN.DEFAULT_TIMEOUT_S)
        self.assertIn(f"(default {default}, max {ceiling})", option["help"])
        self.assertNotIn("--timeout 60 ", run["epilog"])
        self.assertIn(
            f"A script stops after {default} s of host time by default",
            RUN.typescript_declaration(),
        )
        self.assertIn(f"up to {ceiling} s", RUN.typescript_declaration())
        self.assertIn(
            f"A script stops after {default} s of wall time by default", SKILL
        )
        self.assertIn(f"up to {ceiling}.", SKILL)


if __name__ == "__main__":
    unittest.main()
