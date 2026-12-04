"""The agent skill's Code Mode text against the real surface (the DJ team's skill gaps, 11-29): the example check runs and
ends in an assertion, the skill states the CLI-path-is-the-script-path rule, and teammate setup is `help team`."""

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
            ["tap", "type", "key", "look", "expect"],
            seen,
        )
        self.assertIn("Enter the code", " ".join(seen[-1]))
        self.assertIn("Phone number", " ".join(seen[-1]))


class ShellToScript(unittest.TestCase):
    """SURFACE-V2: the CLI path is the Code Mode path, so the skill carries a rule, not a shell-to-script table"""

    def test_there_is_no_shell_to_script_table(self) -> None:
        self.assertNotIn("| Shell (after `frostline`) | Script |", SKILL)
        for old in (
            "`wait-for`",
            "wait-stable",
            "tap-label",
            "push-file",
            "ui-tree",
            "`screenshot`",
        ):
            with self.subTest(old=old):
                self.assertNotIn(old, SKILL)

    def test_the_rule_is_stated_with_real_paths(self) -> None:
        self.assertIn("is the CLI path camelCased", SKILL)
        for path in (
            "d.device.openUrl",
            "d.state.push",
            'd.key("back")',
            "d.wait({still: true})",
            "d.look({image: true})",
        ):
            with self.subTest(path=path):
                self.assertIn(path, SKILL)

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
        declared = Path(RUN.__file__).with_name("fl.d.ts").read_text(encoding="utf-8")
        self.assertIn("on(name: DeviceName): FrostlineDevice;", declared)
        self.assertIn(
            "on(name: string, options: { create: true }): FrostlineDevice;", declared
        )
        self.assertIn('d.on("b", {create: true})', model)
        self.assertIn('d.on("b") and d.on({name: "b"}) are the same', declared)

    def test_react_native_cells(self) -> None:
        text = section("State, network, React Native")
        for words in (
            "no label of their own",
            "d.tap(x, y)",
            "`[x, y, w, h]`",
            "frostline look --raw --json",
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
        run = json.loads((HERE.parent / "verbs.json").read_text())["operations"]["run"]
        option = next(a for a in run["args"] if a["flags"] == ["--timeout"])
        self.assertEqual(option["default"], RUN.DEFAULT_TIMEOUT_S)
        self.assertIn(f"(default {default}, max {ceiling})", option["help"])
        self.assertNotIn("--timeout 60 ", run["cli"]["epilog"])
        self.assertIn(
            f"A script stops after {default} s of host time by default",
            (Path(RUN.__file__).with_name("fl.d.ts").read_text(encoding="utf-8")),
        )
        self.assertIn(
            f"up to {ceiling} s",
            (Path(RUN.__file__).with_name("fl.d.ts").read_text(encoding="utf-8")),
        )
        self.assertIn(
            f"A script stops after {default} s of wall time by default", SKILL
        )
        self.assertIn(f"up to {ceiling}.", SKILL)


if __name__ == "__main__":
    unittest.main()
