"""The agent skill's Code Mode text against the real surface (the DJ team's skill gaps, 11-29): the example check is short and
ends in an assertion (it runs as written: canon/go/codemode/run/guest_skill_linux_test.go), the skill states the
CLI-path-is-the-script-path rule, and teammate setup is `help team`."""

import json
import re
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import frostline_code_mode as CODE  # noqa: E402

SKILL = (HERE.parents[2] / "docs/agent/SKILL.md").read_text(encoding="utf-8")
METHODS = CODE.methods()
DECLARED = (HERE.parent / "fl.d.ts").read_text(encoding="utf-8")


def broker_limit(name: str) -> float:
    """a run's timeout limit as the Go broker declares it (canon/go/codemode/run/broker_linux.go)"""
    source = (HERE.parents[2] / "go/codemode/run/broker_linux.go").read_text(
        encoding="utf-8"
    )
    found = re.search(rf"^\t{name}\s+= ([0-9.]+)$", source, re.M)
    assert found is not None, name
    return float(found.group(1))


DEFAULT_TIMEOUT_S, MAX_TIMEOUT_S = (
    broker_limit("DefaultTimeoutS"),
    broker_limit("MaxTimeoutS"),
)


def section(title: str) -> str:
    return SKILL.split(f"## {title}\n", 1)[1].split("\n## ", 1)[0]


class SavedCheck(unittest.TestCase):
    check = re.findall(r"```ts\n(.*?)```", section("A saved check"), re.S)

    def test_there_is_one_short_check_ending_in_an_assertion(self) -> None:
        self.assertEqual(len(self.check), 1)
        lines = [line for line in self.check[0].splitlines() if line.strip()]
        self.assertLessEqual(len(lines), 12)
        self.assertTrue(lines[-1].startswith("d.expect("), lines[-1])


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
        namespaces = set(CODE.surface()["namespaces"])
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
        declared = DECLARED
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
            "flinv",
            "token create",
            "--core-key",
            "team add",
            "mcp install",
        ):
            self.assertNotIn(moved, SKILL)

    def test_one_script_timeout_everywhere(self) -> None:
        """the DJ team, 11-29: 300 s in the skill, 60 s in `run --help`"""
        from frostline_commands.specs import RunArgs

        default, ceiling = int(DEFAULT_TIMEOUT_S), int(MAX_TIMEOUT_S)
        self.assertEqual(RunArgs().timeout, DEFAULT_TIMEOUT_S)
        run = json.loads((HERE.parent / "verbs.json").read_text())["operations"]["run"]
        option = next(a for a in run["args"] if a["flags"] == ["--timeout"])
        self.assertEqual(option["default"], DEFAULT_TIMEOUT_S)
        self.assertIn(f"(default {default}, max {ceiling})", option["help"])
        self.assertNotIn("--timeout 60 ", run["cli"]["epilog"])
        self.assertIn(
            f"A script stops after {default} s of host time by default",
            DECLARED,
        )
        self.assertIn(
            f"up to {ceiling} s",
            DECLARED,
        )
        self.assertIn(
            f"A script stops after {default} s of wall time by default", SKILL
        )
        self.assertIn(f"up to {ceiling}.", SKILL)


if __name__ == "__main__":
    unittest.main()
