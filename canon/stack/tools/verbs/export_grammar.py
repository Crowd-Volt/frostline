"""Export the legacy argparse grammar for the Go CLI migration."""

import argparse
import json
import os
import re
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import patch

VERBS = Path(__file__).resolve().parent
TOOLS = VERBS.parent
sys.path.insert(0, str(TOOLS))

# Argparse represents paths as strings. Apply semantics from the caller's staging
# routes and from the argument's consumer. App selectors can also be registered names.
IO_KINDS = {
    "frostline": {"dev_overlay": "in-dir"},
    "add": {"source": "in-dir"},
    "artifacts save": {"dest": "out-file"},
    "autopsy": {"run": "in-dir"},
    "bench": {"budgets": "in-file"},
    "audio": {"out": "out-file", "mux": "in-dir"},
    "capture": {"out": "out-dir", "app": "in-dir", "flow": "in-file"},
    "compare": {
        "base_app": "in-dir",
        "head_app": "in-dir",
        "flow": "in-file",
        "out": "out-dir",
    },
    "data": {"target": "in-dir"},
    "doctor": {"out": "out-dir", "redact": "in-file"},
    "explore": {"out": "out-dir", "sign_in_flow": "in-file", "sign_in_env": "env-file"},
    "flow": {
        "file": "in-file",
        "output": "out-dir",
        "app": "in-dir",
        "env_file": "env-file",
    },
    "frame": {"out": "out-file"},
    "ls-prep": {"app": "in-dir"},
    "motion": {"dir": "in-dir"},
    "multitouch": {"path": "in-file"},
    "prewarm": {"app": "in-dir", "shot": "out-file"},
    "push-file": {"app": "in-dir", "source": "in-file"},
    "record": {"out": "out-dir"},
    "relaunch": {"app": "in-dir"},
    "report": {
        "run": "in-dir",
        "out": "out-dir",
        "redact": "in-file",
        "journal": "in-file",
    },
    "run": {"action": "in-file"},
    "screenshot": {"path": "out-file"},
    "snapshot": {"out": "out-dir"},
    "strip": {"recording": "in-dir", "out": "out-dir"},
    "test": {
        "target": "in-dir",
        "xctestrun": "in-file",
        "junit": "out-file",
        "same_path": "in-dir",
        "evidence_dir": "out-dir",
    },
    "take": {"out": "out-dir", "flow": "in-file"},
    "trust": {"target": "in-file"},
    "up": {"target": "in-dir", "app": "in-dir"},
    "exec": {
        "map": "in-dir",
        "same_path": "in-dir",
        "program": "in-file",
        "report": "out-file",
        "diag": "out-file",
        "up": "in-dir",
        "cleanup": "in-dir",
    },
    "setup": {
        "xctest_platform": "in-dir",
        "export_state": "out-file",
        "import_state": "in-file",
    },
    "skill": {"dir": "out-dir"},
    "test --headless": {
        "target": "in-dir",
        "xctestrun": "in-file",
        "junit": "out-file",
        "same_path": "in-dir",
    },
    "update": {"src": "in-file", "xctest_platform": "in-dir"},
}


def argument(
    action: argparse.Action, normal: argparse.Action, path: str | None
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
                argument(action, ordinary, IO_KINDS.get(name, {}).get(action.dest))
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


def separate_parsers() -> Iterator[tuple[str, argparse.ArgumentParser]]:
    import frostline_core
    import frostline_exec
    import frostline_mcp
    import frostline_setup
    import frostline_skill
    import frostline_update

    entry_points = {
        "exec": lambda: frostline_exec.parse([]),
        "mcp": lambda: frostline_mcp.options([]),
        "setup": lambda: frostline_setup.main([]),
        "skill": lambda: frostline_skill.run([]),
        "test --headless": lambda: frostline_exec.test_main([], frostline_core),
        "update": lambda: frostline_update.main([]),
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


def render_files(
    manifest: dict[str, Any], parsers: dict[str, Any]
) -> Iterator[tuple[str, Any]]:
    aliases = manifest["aliases"]
    root = parsers["frostline"]
    root["uncatalogued"] = {
        name: spec
        for name, spec in parsers.items()
        if name != "frostline" and name not in manifest["verbs"]
    }
    yield "root.json", root
    for name, entry in manifest["verbs"].items():
        parent = name.split()[0]
        yield (
            name + ".json",
            {
                "name": name,
                "aliases": [
                    alias for alias, target in aliases.items() if target == name
                ],
                "impl": "legacy",
                "manifest": {
                    key: value for key, value in entry.items() if key != "exposure"
                },
                "grammar": parsers.get(name),
                "inherits": parent
                if name not in parsers and parent in parsers
                else None,
            },
        )
    install = TOOLS.parent / "kit/install.sh"
    keep = re.findall(r'env_keep \+= \\"([^"\\]+)\\"', install.read_text())
    yield "env_keep.json", [name for group in keep for name in group.split()]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    manifest = json.loads((TOOLS / "verbs.json").read_text())
    stale = []
    for name, data in render_files(manifest, collect()):
        path = VERBS / name
        content = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
        if args.check:
            if not path.is_file() or path.read_text() != content:
                stale.append(name)
        else:
            path.write_text(content)
    if stale:
        parser.exit(1, f"Stale verb grammar: {', '.join(stale)}\n")


if __name__ == "__main__":
    main()
