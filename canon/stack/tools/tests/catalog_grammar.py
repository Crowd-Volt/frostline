"""The argparse grammar of the Python parsers, in the catalog's shape: the test side of the Python-tree-equals-catalog check."""

import argparse
import os
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))

# Argparse represents paths as strings. Apply semantics from the caller's staging
# routes and from the argument's consumer. App selectors can also be registered names.
IO_KINDS = {
    "frostline": {"dev_overlay": "in-dir"},
    "app add": {"source": "in-dir"},
    "artifacts save": {"dest": "out-file"},
    "test flow": {
        "file": "flow-tree",
        "output": "out-dir",
        "failure_as": "out-file",
        "app": "app-or-path",
        "env_file": "env-file",
    },
    "_prewarm": {"app": "in-dir", "shot": "out-file"},
    "state push": {"app": "app-or-path", "source": "in-file"},
    "frame": {"out": "out-dir"},
    "motion": {"dir": "in-dir", "plot": "out-file"},
    "record": {"out": "deferred-out-dir"},
    "relaunch": {"app": "app-or-path"},
    "report": {"out": "out-dir", "redact": "in-file"},
    "run": {"action": "in-file"},
    "look": {"out": "out-file"},
    "test xctest": {
        "target": "test-bundle",
        "junit": "out-file",
        "same_path": "in-dir",
        "evidence_dir": "out-dir",
    },
    "device trust": {"certificate": "in-file"},
    "device untrust": {"certificate": "in-file"},
    "watch": {"out": "out-dir"},
    "up": {"target": "app-or-path", "app": "app-or-path", "secrets": "env-file"},
    "setup": {
        "xctest_platform": "in-dir",
        "export_state": "out-file",
        "import_state": "in-file",
    },
    "test xctest --headless": {
        "target": "test-bundle",
        "junit": "out-file",
        "same_path": "in-dir",
    },
    "update": {"src": "in-file", "xctest_platform": "in-dir"},
}


# An argument's kind that depends on another argument's value: `motion DIR` is a folder the readers read and the folder `stop` writes.
IO_WHEN = {
    "motion": {"dir": ("action", {"stop": "out-dir"})},
    "gesture": {"values": ("kind", {"multitouch": "in-file"})},
}


def argument(
    action: argparse.Action,
    normal: argparse.Action,
    path: str | None,
    when: tuple[str, dict[str, str]] | None = None,
) -> dict[str, Any]:
    result = {
        "name": action.dest,
        "flags": action.option_strings,
        "action": type(action)
        .__name__.removeprefix("_")
        .removesuffix("Action")
        .lower(),
        "type": getattr(action.type, "__name__", "str"),
        "choices": list(action.choices) if action.choices is not None else None,
        "nargs": action.nargs,
        "default": action.default,
        "required": action.required,
        "help": normal.help,
        "metavar": action.metavar,
        "const": action.const,
    }
    if action.help != normal.help:
        result["advanced_help"] = action.help
    if path:
        result["io_kind"] = path
    if when:
        result["io_when"] = {"arg": when[0], "kinds": when[1]}
    return result


def parser_specs(
    normal: argparse.ArgumentParser,
    advanced: argparse.ArgumentParser,
    name: str = "frostline",
) -> dict[str, Any]:
    subparsers = {}
    arguments = []
    for action, ordinary in zip(advanced._actions, normal._actions, strict=True):
        if isinstance(action, argparse._SubParsersAction):
            if not isinstance(ordinary, argparse._SubParsersAction):
                raise ValueError(f"Subparser structure differs for {name}")
            choices = list(action.choices)
            arguments.append(argument(action, ordinary, None))
            for choice in choices:
                path = choice if name == "frostline" else f"{name} {choice}"
                subparsers.update(
                    parser_specs(ordinary.choices[choice], action.choices[choice], path)
                )
            pseudo = [
                {"name": choice.dest, "help": choice.help, "metavar": choice.metavar}
                for choice in action._choices_actions
            ]
            arguments[-1]["choice_help"] = pseudo
        else:
            arguments.append(
                argument(
                    action,
                    ordinary,
                    IO_KINDS.get(name, {}).get(action.dest),
                    IO_WHEN.get(name, {}).get(action.dest),
                )
            )
    config = {
        "prog": normal.prog,
        "description": normal.description,
        "epilog": normal.epilog,
        "usage": normal.usage,
        "formatter": getattr(normal.formatter_class, "__name__", "HelpFormatter"),
        "allow_abbrev": normal.allow_abbrev,
        "defaults": normal._defaults,
        "arguments": arguments,
        "groups": [
            {
                "title": group.title,
                "description": group.description,
                "members": [
                    advanced._actions.index(action) for action in group._group_actions
                ],
            }
            for group in advanced._action_groups
        ],
        "mutex": [
            {
                "required": group.required,
                "members": [
                    advanced._actions.index(action) for action in group._group_actions
                ],
            }
            for group in advanced._mutually_exclusive_groups
        ],
    }
    if advanced.epilog != normal.epilog:
        config["advanced_epilog"] = advanced.epilog
    return {name: config, **subparsers}


class CapturedParser(Exception):
    def __init__(self, parser: argparse.ArgumentParser) -> None:
        self.parser = parser


def capture(parser: argparse.ArgumentParser, *_args: object, **_kwargs: object) -> None:
    # Stop at argument parsing, before any command handler can run.
    raise CapturedParser(parser)


def mcp_options(argv: list[str]) -> argparse.Namespace:
    """The `frostline mcp` grammar. The Go front serves MCP (canon/go/cmd/frostline/mcp.go); this keeps the catalog's
    parser for it, as frostline_mcp.options declared it."""
    parser = argparse.ArgumentParser(prog="frostline mcp")
    parser.add_argument("--device")
    parser.add_argument(
        "--client-files",
        action="store_true",
        help="the laptop client started this server and sends check files as text; a file path is refused",
    )
    return parser.parse_args(argv)


def separate_parsers() -> Iterator[tuple[str, argparse.ArgumentParser]]:
    import frostline_core
    import frostline_exec
    import frostline_setup
    import frostline_update

    entry_points = {
        "exec": lambda: frostline_exec.parse([]),
        "mcp": lambda: mcp_options([]),
        "setup": lambda: frostline_setup.main([]),
        "test xctest --headless": lambda: frostline_exec.test_main([], frostline_core),
        "update": lambda: frostline_update.main([], include_lab_validation=False),
    }
    with patch.object(argparse.ArgumentParser, "parse_args", capture):
        for name, entry_point in entry_points.items():
            try:
                entry_point()
            except CapturedParser as captured:
                yield name, captured.parser
            else:
                raise ValueError(f"No parser found for {name}")


def collect() -> dict[str, Any]:
    os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
    os.environ.setdefault("FROSTLINE_STATE", "/tmp")
    import frostline_core

    old_advanced = frostline_core.ADVANCED
    try:
        frostline_core.ADVANCED = False
        normal = frostline_core.parser()
        frostline_core.ADVANCED = True
        advanced = frostline_core.parser()
    finally:
        frostline_core.ADVANCED = old_advanced
    specs = parser_specs(normal, advanced)
    for name, parser in separate_parsers():
        specs.update(parser_specs(parser, parser, name))
    for name, kinds in IO_KINDS.items():
        names = {
            argument["name"] for argument in specs.get(name, {}).get("arguments", ())
        }
        if missing := kinds.keys() - names:
            raise ValueError(
                f"{name} I/O annotations refer to unknown arguments: {sorted(missing)}"
            )
    return specs
