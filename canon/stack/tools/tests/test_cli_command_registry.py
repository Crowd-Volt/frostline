"""Exercise the generated flags, contracts, and plans without a device."""

import argparse
import json
import os
import subprocess
import sys
import tempfile
import unittest
from dataclasses import FrozenInstanceError, fields
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))

from frostline_commands import tap, up_plan  # noqa: E402
from frostline_commands.registry import COMMANDS  # noqa: E402
from frostline_commands.schema import Route  # noqa: E402
from frostline_commands.up import UpArgs  # noqa: E402
from generate_fl_types import render  # noqa: E402


class RegistryContract(unittest.TestCase):
    def test_import_and_parser_do_not_load_handlers(self) -> None:
        script = """
import sys
import frostline

def loaded_handlers():
    declarations = {"defaults", "host", "interactive_specs", "registry", "schema", "specs"}
    return sorted(
        name for name in sys.modules
        if name.startswith("frostline_commands.")
        and name.removeprefix("frostline_commands.") not in declarations
    )

assert not loaded_handlers(), loaded_handlers()
from frostline_core import parser
assert parser(command="look").parse_args(["look"]).cmd == "look"
assert not loaded_handlers(), loaded_handlers()
assert parser().parse_args(["look"]).cmd == "look"
assert not loaded_handlers(), loaded_handlers()
"""
        with tempfile.TemporaryDirectory() as state:
            env = dict(os.environ, FROSTLINE_HOME=state, FROSTLINE_STATE=state)
            result = subprocess.run(
                [sys.executable, "-B", "-c", script],
                cwd=TOOLS,
                env=env,
                capture_output=True,
                text=True,
            )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_look_dispatch_builds_only_its_subparser(self) -> None:
        script = """
import argparse
import sys

sys.argv = ["frostline", "look"]
import frostline
original = argparse._SubParsersAction.add_parser
built = []

def add_parser(self, name, **kwargs):
    built.append(name)
    return original(self, name, **kwargs)

argparse._SubParsersAction.add_parser = add_parser
try:
    frostline.main()
except SystemExit as error:
    assert error.code == 2, error.code  # the Go core's verb: this CLI only parses it
assert built == ["look"], built
"""
        with tempfile.TemporaryDirectory() as state:
            env = dict(
                os.environ,
                FROSTLINE_HOME=state,
                FROSTLINE_STATE=state,
                FROSTLINE_OUTPUT="json",
                FL_FAKE_SESSIONS=os.path.join(state, "fake-sessions.json"),
                PYTHONPATH=os.path.join(
                    os.path.dirname(os.path.abspath(__file__)), "fake_core"
                ),
            )
            result = subprocess.run(
                [sys.executable, "-B", "-c", script],
                cwd=TOOLS,
                env=env,
                capture_output=True,
                text=True,
            )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)

    def test_advertised_flags_and_defaults(self) -> None:
        env = dict(
            os.environ, FROSTLINE_HOME=str(TOOLS.parent), FROSTLINE_OUTPUT="json"
        )
        args = [
            sys.executable,
            "-B",
            "-c",
            """import argparse, json, frostline_core
from frostline_commands.registry import COMMANDS
parser = frostline_core.parser()
subparsers = next(action for action in parser._actions if isinstance(action, argparse._SubParsersAction))
positionals = {"_shot": ["capture.png"], "_blob": ["stat", "0" * 64], "_owner": ["list", "device"], "_session": ["list"], "_enroll": ["mint", "x"], "device claim": ["s1"], "_evidence": ["capture.png"], "device rotate": ["portrait"], "double-tap": ["1"], "gesture": ["pinch"], "hold": ["1"],  "app add": ["Missing.app"], "state push": ["Missing", "/f"], "app remove": ["Missing"], "state save": ["login"], "state restore": ["login"], "state rm": ["login"], "test": ["Missing"], "record": ["capture"], "motion": ["start"], "do": ["-"], "_read-run": ["last"], "flow": ["flow.yaml"]}
paths = {"test": ["test", "xctest"], "flow": ["test", "flow"]}   # test and flow are the two actions of `test`; a path verb ("state push") is its own words


def parser_of(name):
    path = paths.get(name, name.split(" "))
    found = subparsers.choices[path[0]]
    for word in path[1:]:
        found = next(a for a in found._actions if isinstance(a, argparse._SubParsersAction)).choices[word]
    return found


print(json.dumps({
    command.name: {
        "options": [action.dest for action in parser_of(command.name)._actions],
        "defaults": vars(parser.parse_args([*paths.get(command.name, command.name.split(" ")), *positionals.get(command.name, [])])),
    }
    for command in COMMANDS
}))
""",
        ]
        with tempfile.TemporaryDirectory() as state:
            env["FROSTLINE_STATE"] = state
            result = subprocess.run(
                args, cwd=TOOLS, env=env, capture_output=True, text=True
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        advertised = json.loads(result.stdout)
        for command in COMMANDS:
            with self.subTest(command=command.name):
                self.assertIn(Route.LOCAL, command.routes)
                for option in fields(command.args_type):
                    if flag := option.metadata.get("flag"):
                        self.assertIn(
                            flag.dest or option.name,
                            advertised[command.name]["options"],
                        )
                parsed_defaults = argparse.Namespace(
                    **advertised[command.name]["defaults"]
                )
                args_object = command.bind(parsed_defaults)
                defaults = vars(parsed_defaults).copy()
                for option in fields(args_object):
                    flag = option.metadata.get("flag")
                    if flag and (
                        flag.required
                        or (not flag.names[0].startswith("-") and flag.nargs is None)
                    ):
                        defaults.pop(option.name, None)
                self.assertEqual(
                    command.bind(argparse.Namespace(**defaults)),
                    command.bind(argparse.Namespace()),
                )
                if arguments := fields(args_object):
                    first = arguments[0].name
                    with self.assertRaises(FrozenInstanceError):
                        setattr(args_object, first, getattr(args_object, first))

    def test_skill_and_code_mode_contract(self) -> None:
        result = subprocess.run(
            [sys.executable, "-B", str(TOOLS / "generate_cli_reference.py"), "--check"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        manifest = json.loads((TOOLS / "verbs.json").read_text())
        self.assertTrue(
            {"tap", "up"}
            <= {
                op["agent"]["path"]
                for op in manifest["operations"].values()
                if "agent" in op
            }
        )
        self.assertEqual(render(manifest), (TOOLS / "fl.d.ts").read_text())

    def test_ordered_app_arguments_are_immutable(self) -> None:
        from frostline_commands.up import COMMAND

        values = ["first", "secret-name", "last"]
        args = COMMAND.bind(argparse.Namespace(app_arg=values))
        values.clear()
        self.assertEqual(args.app_arg, ("first", "secret-name", "last"))


class Plans(unittest.TestCase):
    def test_up_uses_one_host_budget(self) -> None:
        self.assertEqual(up_plan.readiness(None, None), up_plan.Readiness(300, None))
        longer_ui = up_plan.readiness(40, 60)
        self.assertEqual(longer_ui.seconds, 60)
        self.assertIn("--ui-timeout 60 s is longer", longer_ui.warning or "")

    def test_up_target_and_variant(self) -> None:
        args = UpArgs(exec_host=True, auto_allow_alerts=True, location="12.5,-13")
        expected = up_plan.LaunchTarget(
            "settings", 1800, "alertallow+location.12.5_-13"
        )
        self.assertEqual(up_plan.target_plan(args, None), expected)
        with self.assertRaisesRegex(
            up_plan.LaunchUsage, "--idle goes with --exec-host"
        ):
            up_plan.target_plan(UpArgs(idle="30m"), None)
        with self.assertRaisesRegex(up_plan.LaunchUsage, "give the location once"):
            up_plan.target_plan(UpArgs(variant="location.1_2", location="3,4"), "App")
        self.assertEqual(up_plan.clock_variant("device", 8), ("device+timescale.8", 8))
        self.assertEqual(up_plan.development_variant("services"), "services")

    def test_tap_selects_one_target(self) -> None:
        self.assertEqual(tap.plan(tap.TapArgs(x=1, y=2)), tap.Target.POINT)
        self.assertEqual(tap.plan(tap.TapArgs(x="@e5~s1")), tap.Target.POINT)
        self.assertEqual(tap.plan(tap.TapArgs(text="Example")), tap.Target.TEXT)
        with self.assertRaisesRegex(ValueError, "tap takes X Y or REF"):
            tap.plan(tap.TapArgs(x=1))
