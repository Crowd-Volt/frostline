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
    "device push": {"payload": "in-file"},
    "device media": {"files": "in-file"},
    "device camera": {"image": "in-file"},
    "test save": {"out": "out-file"},
    "tap": {"out": "out-file"},
    "device profile": {"out": "out-file"},
    "net fake": {"file": "in-file"},
    "net record": {"out": "out-file"},
    "net replay": {"file": "in-file"},
    "device trust": {"certificate": "in-file"},
    "device untrust": {"certificate": "in-file"},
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
    "device spawn": {"same_path": "in-dir", "evidence_dir": "out-dir"},
    "update": {"src": "in-file", "xctest_platform": "in-dir"},
}


# An argument's kind that depends on another argument's value: `gesture multitouch VALUES` is a file.
IO_WHEN = {
    "gesture": {"values": ("kind", {"multitouch": "in-file"})},
}


# What each argument that carries a name reaches besides the call's own device (REVIEW-2006 G6): a free string declares it here,
# whatever its name says; a flag, a number or a choice names nothing unless it is listed (down --all reaches every device). The core's
# custody check reads the catalog's "reach" (service/custody.go): device, session (an agent session's a-ID device), run, snapshot,
# snapshot-or-device, every, none.
REACHES = {
    "_admit": {"bundle": "none", "build": "none", "for_device": "none"},
    "_blob": {"action": "none", "sha": "none"},
    "_cache-build": {"app": "none", "variant": "none", "why": "none"},
    "_cache-kick": {"app": "none"},
    "_enroll": {"action": "none", "value": "none"},
    "_evidence": {"name": "none"},
    "_forward-agent": {"id": "none", "name": "none"},
    "_forward-ended": {"id": "none", "why": "none"},
    "_ls-prep": {"app": "none"},
    "_ocr": {"text": "none"},
    "_order-check": {"app": "none", "sid": "run", "variant": "none"},
    "_prewarm": {
        "app": "none",
        "cpus": "none",
        "runtime": "none",
        "shot": "none",
        "variant": "none",
    },
    "_read-run": {"run": "run", "session": "run"},
    "_record-capture": {"argv": "none"},
    "_session": {
        "action": "none",
        "device": "device",
        "doc": "none",
        "expect": "none",
        "fields": "none",
    },
    "_shot": {"name": "none"},
    "_supervise": {
        "overlay_source": "none",
        "resume_sha256": "none",
        "sid": "run",
        "step": "none",
    },
    "_test-step": {"argv": "none"},
    "_pool-refill": {"token": "none"},
    "_warm-app": {"app": "none", "bundle_id": "none", "name": "none"},
    "app add": {
        "from_name": "none",
        "keep": "none",
        "name": "none",
        "source": "none",
        "source_sig": "none",
    },
    "app remove": {"target": "none"},
    "artifacts list": {"cursor": "none"},
    "artifacts read": {"id": "none"},
    "artifacts save": {"dest": "none", "id": "none"},
    "autopsy": {"run": "run"},
    "device appearance": {"style": "none", "wait": "none"},
    "device claim": {"session": "session"},
    "device open-url": {"url": "none", "wait": "none"},
    "device clipboard": {"set": "none"},
    "device push": {
        "bundle": "none",
        "payload": "none",
        "payload_text": "none",
        "wait": "none",
    },
    "device privacy": {"change": "none", "bundle": "none", "service": "none"},
    "device face-id": {"change": "none", "wait": "none"},
    "test save": {"out": "none"},
    "device profile": {
        "change": "none",
        "seconds": "none",
        "rate": "none",
        "out": "none",
    },
    "device memory": {"change": "none", "who": "none"},
    "device background-task": {
        "task": "none",
        "kind": "none",
        "timeout": "none",
        "expire_after": "none",
    },
    "device web": {
        "script": "none",
        "page": "none",
        "console": "none",
        "timeout": "none",
    },
    "device haptics": {},
    "device at": {
        "place": "none",
        "tap": "none",
        "times": "none",
        "timeout": "none",
        "step": "none",
        "places": "none",
    },
    "device location": {"change": "none", "points": "none", "speed": "none"},
    "device motion": {
        "change": "none",
        "attitude": "none",
        "user_accel": "none",
        "rotation": "none",
    },
    "device camera": {"change": "none", "image": "none", "code": "none"},
    "device bluetooth": {
        "change": "none",
        "peripherals": "none",
        "peripheral": "none",
        "characteristic": "none",
        "value": "none",
    },
    "device conditions": {
        "preset": "none",
        "delay": "none",
        "jitter": "none",
        "down": "none",
        "up": "none",
        "loss": "none",
        "drops": "none",
        "port": "none",
        "slower": "none",
        "seed": "none",
        "save": "none",
        "remove": "none",
    },
    "device keyboard": {"change": "none", "id": "none"},
    "device accessibility": {
        "text_size": "none",
        "contrast": "none",
        "reduce_motion": "none",
    },
    "device media": {"change": "none", "files": "none"},
    "device home": {"seconds": "none"},
    "device hold": {"owner": "none"},
    "device release": {"owner": "none"},
    "device ask": {"why": "none"},
    "device rotate": {"orientation": "none"},
    "device posture": {"state": "none"},
    "device trust": {"certificate": "none"},
    "device untrust": {"certificate": "none"},
    "doctor": {"requires": "none"},
    "down": {"all": "every", "session": "run", "unclaimed": "every", "why": "none"},
    "device spawn": {
        "args": "none",
        "env": "none",
        "evidence_dir": "none",
        "program": "none",
        "same_path": "none",
    },
    "expect": {
        "gone": "none",
        "pixel": "none",
        "step": "none",
        "timeout": "none",
        "visible": "none",
    },
    "frame": {"out": "none"},
    "frostline": {"dev_overlay": "none"},
    "gesture": {
        "expect_timeout": "none",
        "expect_visible": "none",
        "ms": "none",
        "plan_json": "none",
        "surprise_config": "none",
        "values": "none",
    },
    "help": {"topic": "none"},
    "key": {
        "expect_timeout": "none",
        "expect_visible": "none",
        "keep_target": "none",
        "name": "none",
        "surprise_config": "none",
        "surprise_key": "none",
        "timeline": "none",
    },
    "logs": {"broker_window": "none", "grep": "none", "run": "run", "service": "none"},
    "look": {"out": "none", "zoom": "none"},
    "mcp": {"device": "device"},
    "net forward": {"alias": "none", "port": "none", "to": "none"},
    "net probe": {"contains": "none", "url": "none"},
    "net calls": {
        "id": "none",
        "url": "none",
        "failed": "none",
        "last": "none",
        "show": "none",
    },
    "net fake": {
        "url": "none",
        "method": "none",
        "status": "none",
        "body": "none",
        "file": "none",
        "header": "none",
        "delay": "none",
        "fail": "none",
        "times": "none",
        "fake_json": "none",
    },
    "net clear": {"id": "none"},
    "net record": {
        "out": "none",
        "url": "none",
        "match": "none",
        "include_mutations": "none",
        "include_errors": "none",
    },
    "net replay": {
        "file": "none",
        "strict": "none",
        "match": "none",
        "keep": "none",
    },
    "record": {
        "element": "none",
        "out": "none",
        "owner": "none",
        "received": "none",
        "rect": "none",
        "region": "none",
        "scale": "none",
        "seconds": "none",
    },
    "relaunch": {"app": "none"},
    "report": {"out": "none", "redact": "none", "run": "run"},
    "run": {"action": "none", "name": "run"},
    "setup": {
        "arch": "none",
        "base_layer_module": "none",
        "build": "none",
        "cache_dir": "none",
        "export_image": "none",
        "export_state": "none",
        "import_from": "none",
        "import_image": "none",
        "import_state": "none",
        "key": "none",
        "log": "none",
        "prewarm_app": "none",
        "prewarm_variant": "none",
        "runtime": "none",
        "runtime_layer": "none",
        "runtime_tools_dmg": "none",
        "tools_dir": "none",
        "xctest_platform": "none",
    },
    "state clear": {"app": "none"},
    "state push": {"app": "none", "dest": "none", "source": "none"},
    "state restore": {"name": "snapshot"},
    "state rm": {"name": "snapshot"},
    "state save": {"app": "none", "name": "snapshot"},
    "swipe": {
        "after": "none",
        "expect_timeout": "none",
        "expect_visible": "none",
        "keep_target": "none",
        "ms": "none",
        "surprise_config": "none",
        "surprise_key": "none",
    },
    "tap": {
        "expect_gone": "none",
        "expect_timeout": "none",
        "expect_visible": "none",
        "out": "none",
        "set": "none",
        "step": "none",
        "surprise_config": "none",
        "text": "none",
        "wait": "none",
        "x": "none",
    },
    "test flow": {
        "app": "none",
        "app_id": "none",
        "config": "none",
        "device_type": "none",
        "env": "none",
        "env_file": "none",
        "exclude_tags": "none",
        "failure_as": "none",
        "file": "none",
        "flow_root": "none",
        "include_tags": "none",
        "pin": "none",
        "timings": "none",
        "output": "none",
        "runtime": "none",
        "secrets": "none",
        "status_bar_time": "none",
        "until": "none",
        "variant": "none",
    },
    "test xctest": {
        "cpus": "none",
        "device_type": "none",
        "evidence_dir": "none",
        "junit": "none",
        "language": "none",
        "locale": "none",
        "max_tests_per_session": "none",
        "minutes": "none",
        "name": "none",
        "only": "none",
        "part": "none",
        "path_alias": "none",
        "same_path": "none",
        "status_bar_time": "none",
        "target": "none",
        "target_name": "none",
        "variant": "none",
        "xctestrun": "none",
        "runtime": "none",
    },
    "test xctest --headless": {
        "junit": "none",
        "only": "none",
        "path_alias": "none",
        "same_path": "none",
        "staged": "none",
        "target": "none",
        "target_name": "none",
        "up": "none",
        "xctestrun": "none",
    },
    "type": {
        "expect_timeout": "none",
        "expect_visible": "none",
        "into": "none",
        "keep_target": "none",
        "submit": "none",
        "surprise_config": "none",
        "surprise_key": "none",
        "text": "none",
        "text2": "none",
    },
    "up": {
        "app": "none",
        "app_arg": "none",
        "cpus": "none",
        "device_type": "none",
        "fixture_route": "none",
        "from_device": "snapshot",
        "idle": "none",
        "label": "none",
        "language": "none",
        "locale": "none",
        "location": "none",
        "minutes": "none",
        "name": "none",
        "private": "none",
        "requires": "none",
        "runtime": "none",
        "secret_env": "none",
        "secrets": "none",
        "standby_idle": "none",
        "state": "none",
        "status_bar_time": "none",
        "take_over_data": "run",
        "target": "none",
        "timezone": "none",
        "date": "none",
        "variant": "none",
    },
    "fork": {"name": "device", "url": "none", "for_run": "none"},
    "update": {"sha256": "none", "src": "none", "xctest_platform": "none"},
    "wait": {
        "cond": "none",
        "ignore": "none",
        "label": "none",
        "ms": "none",
        "or_after": "none",
        "region": "none",
        "timeout": "none",
    },
}

# Actions that carry no name a caller chooses: a flag, a count, a constant, help.
NAMELESS_ACTIONS = (
    argparse._HelpAction,
    argparse._VersionAction,
    argparse._StoreTrueAction,
    argparse._StoreFalseAction,
    argparse._CountAction,
    argparse._StoreConstAction,
    argparse._AppendConstAction,
    argparse._SubParsersAction,
)


def reach_of(path: str, action: argparse.Action) -> str:
    """the catalog's reach of one argument: REACHES, else none for a flag, a choice or a number"""
    if getattr(action, "front", False):
        return "none"  # the Go front consumes it: it never reaches the core
    declared = REACHES.get(path, {}).get(action.dest)
    if declared is not None:
        return declared
    if (
        isinstance(action, NAMELESS_ACTIONS)
        or action.choices is not None
        or action.type in (int, float, bool)
    ):
        return "none"
    raise ValueError(  # a custom type may carry a name (REVIEW-2006b H3): it declares its reach like a string does
        f"{path} {action.dest}: an argument that carries a free string or a custom type declares its reach in REACHES"
    )


def argument(
    action: argparse.Action,
    normal: argparse.Action,
    path: str | None,
    when: tuple[str, dict[str, str]] | None = None,
    reach: str = "none",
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
    result["reach"] = reach
    if getattr(action, "front", False):
        result["front"] = True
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
            arguments.append(
                argument(action, ordinary, None, None, reach_of(name, action))
            )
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
                    reach_of(name, action),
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
    parser.add_argument(
        "--device", help="the device the server drives (default: FROSTLINE_DEVICE)"
    )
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
    for name, reaches in REACHES.items():
        names = {
            argument["name"] for argument in specs.get(name, {}).get("arguments", ())
        }
        if missing := reaches.keys() - names:
            raise ValueError(
                f"{name} reach annotations refer to unknown arguments: {sorted(missing)}"
            )
    for name, kinds in IO_KINDS.items():
        names = {
            argument["name"] for argument in specs.get(name, {}).get("arguments", ())
        }
        if missing := kinds.keys() - names:
            raise ValueError(
                f"{name} I/O annotations refer to unknown arguments: {sorted(missing)}"
            )
    return specs
