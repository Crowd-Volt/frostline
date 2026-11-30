"""Export the legacy argparse grammar for the Go CLI migration."""

import argparse
import json
import os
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
    "data": {"target": "app-or-path"},
    "doctor": {"out": "out-dir", "redact": "in-file"},
    "flow": {
        "file": "in-file",
        "output": "out-dir",
        "app": "app-or-path",
        "env_file": "env-file",
        "secrets": "env-file",
    },
    "frame": {"out": "out-dir"},
    "ls-prep": {"app": "app-or-path"},
    "motion": {"dir": "in-dir", "plot": "out-file"},
    "multitouch": {"path": "in-file"},
    "prewarm": {"app": "in-dir", "shot": "out-file"},
    "push-file": {"app": "app-or-path", "source": "in-file"},
    "record": {"out": "deferred-out-dir"},
    "relaunch": {"app": "app-or-path"},
    "report": {
        "run": "in-dir",
        "out": "out-dir",
        "redact": "in-file",
        "journal": "in-file",
    },
    "run": {"action": "in-file"},
    "screenshot": {"path": "out-file"},
    "snapshot": {"out": "out-dir"},
    "test": {
        "target": "test-bundle",
        "xctestrun": "in-file",
        "junit": "out-file",
        "same_path": "in-dir",
        "evidence_dir": "out-dir",
    },
    "take": {"out": "out-dir", "flow": "in-file"},
    "trust": {"target": "in-file"},
    "up": {"target": "app-or-path", "app": "app-or-path", "secrets": "env-file"},
    "exec": {
        "same_path": "in-dir",
        "program": "in-file",
        "report": "out-file",
        "diag": "out-file",
        "up": "app-or-path",
        "cleanup": "in-dir",
    },
    "setup": {
        "xctest_platform": "in-dir",
        "export_state": "out-file",
        "import_state": "in-file",
    },
    "skill": {"dir": "out-dir"},
    "test --headless": {
        "target": "test-bundle",
        "xctestrun": "in-file",
        "junit": "out-file",
        "same_path": "in-dir",
    },
    "update": {"src": "in-file", "xctest_platform": "in-dir"},
}


# An argument's kind that depends on another argument's value: `motion DIR` is a folder the readers read and the folder `stop` writes.
IO_WHEN = {"motion": {"dir": ("action", {"stop": "out-dir"})}}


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
    parser.add_argument("--list-tools", action="store_true")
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
    import frostline_skill
    import frostline_update

    entry_points = {
        "exec": lambda: frostline_exec.parse([]),
        "mcp": lambda: mcp_options([]),
        "setup": lambda: frostline_setup.main([]),
        "skill": lambda: frostline_skill.run([]),
        "test --headless": lambda: frostline_exec.test_main([], frostline_core),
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
    import frostline_cliux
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
    root = specs["frostline"]
    root["verb_hints"] = frostline_cliux.VERB_HINTS
    root["flag_hints"] = {
        f"{verb} {flag}": hint
        for (verb, flag), hint in frostline_cliux.FLAG_HINTS.items()
    }
    root["extra_verbs"] = list(frostline_cliux.EXTRA_VERBS)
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


# Verbs frostline-core serves with its own Go handler: the registry cmd/frostline-core
# builds (service.Natives), which a test holds equal to this set. Every other verb runs
# the Python CLI.
NATIVE = frozenset(
    {
        "add",
        "_blob",
        "_owner",
        "_session",
        "_enroll",
        "apps",
        "audio",
        "back",
        "devices",
        "down",
        "expect",
        "find",
        "forward",
        "frame",
        "key",
        "logs",
        "look",
        "ps",
        "relaunch",
        "remove",
        "motion",
        "multitouch",
        "net",
        "open-url",
        "screenshot",
        "swipe",
        "tap",
        "tap-label",
        "type",
        "ui-tree",
        "up",
        "wait-for",
        "wait-stable",
    }
)


def core_routes(manifest: dict[str, Any]) -> dict[str, str]:
    admitted = manifest["core_admitted"]
    public = {
        name
        for name in manifest["verbs"]
        if not name.startswith("_") and " " not in name
    }
    if len(admitted) != len(set(admitted)) or set(admitted) - public:
        raise ValueError("core_admitted must contain unique public verb names")
    forms = manifest["public_forms"]
    if set(forms) != set(admitted) or any(
        not isinstance(form, str) or not form for form in forms.values()
    ):
        raise ValueError("public_forms must describe every registered core verb")
    return {name: "public" if forms[name] == "all-b10" else "core" for name in admitted}


def render_files(
    manifest: dict[str, Any], parsers: dict[str, Any]
) -> Iterator[tuple[str, Any]]:
    aliases = manifest["aliases"]
    root = parsers["frostline"]
    root["core_routes"] = core_routes(manifest)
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
                "impl": "go" if name in NATIVE else "legacy",
                "manifest": {
                    key: value for key, value in entry.items() if key != "exposure"
                },
                "grammar": parsers.get(name),
                "inherits": parent
                if name not in parsers and parent in parsers
                else None,
            },
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    manifest = json.loads((TOOLS / "verbs.json").read_text())
    stale = []
    paths = [
        (VERBS / name, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        for name, data in render_files(manifest, collect())
    ]
    routing = {
        "verbs": core_routes(manifest),
        "aliases": manifest["aliases"],
        "go": sorted(name for name in NATIVE if not name.startswith("_")),
    }
    paths.append(
        (
            TOOLS / "core-dispatch.json",
            json.dumps(routing, separators=(",", ":")) + "\n",
        )
    )
    for path, content in paths:
        if args.check:
            if not path.is_file() or path.read_text() != content:
                stale.append(path.name)
        else:
            path.write_text(content)
    if stale:
        parser.exit(1, f"Stale verb grammar: {', '.join(stale)}\n")


if __name__ == "__main__":
    main()
