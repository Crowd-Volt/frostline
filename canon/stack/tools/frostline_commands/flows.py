"""CLI declarations and effects for flow execution and run inspection."""

import argparse
import re
import signal
from dataclasses import dataclass
from pathlib import Path
from typing import TypeVar

import frostline_do as DO
import frostline_human as H
import frostline_maestro as MAE
import frostline_report as FR

from .host import Host
from .schema import Command, Result, Route, Visibility, flag

Redacted = TypeVar("Redacted")


@dataclass(frozen=True, slots=True)
class DoArgs:
    source: str | None = flag(
        None, "source", choices=("-",), help="read the JSON step sequence from stdin"
    )
    only: str | None = flag(
        None,
        "--only",
        choices=("buttons", "fields", "text", "all"),
        help="return compact rows from the last screen",
    )


def do(a: DoArgs, host: Host) -> Result:
    return DO.command(
        argparse.Namespace(only=a.only),
        host._DEV_ARG,
        lambda args, **kwargs: flow(args, host, **kwargs),
        host.Fail,
        host.FOCUSED_TAP_NOTE,
    )


DO_COMMAND = Command(
    name="do",
    args_type=DoArgs,
    handler=do,
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="run a JSON sequence of input actions and label checks from stdin",
    examples=("frostline do --json - < steps.json",),
    manifest_verbs={
        "do": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 300,
            },
            "kit": [
                "frostline.py",
                "frostline_commands/flows.py",
                "frostline_commands/host.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_do.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_maestro.py",
                "frostline_parser.py",
            ],
            "policy": ["do", "free"],
            "skill": False,
            "not_in_skill": "Inline steps are not a check: agents keep checks as files and run them (frostline run FILE, execute({file})).",
            "cli_only": "Use code mode for typed device operations.",
        }
    },
)


@dataclass(frozen=True, slots=True)
class RunArgs:
    action: str | None = flag(
        None,
        "action",
        nargs="?",
        help="show | list | - (script from stdin) | FILE.js | FILE.ts",
    )
    name: str = flag(
        "last", "name", nargs="?", help="show: last (default) or a run name"
    )
    code: str | None = flag(None, "-c", dest="code", help="inline script for code mode")
    types: bool = flag(
        False,
        "--types",
        action="store_true",
        help="print the code-mode TypeScript declaration",
    )
    lang: str | None = flag(
        None,
        "--lang",
        choices=("js", "ts"),
        help="script language (default: file extension or js)",
    )
    timeout: float = flag(
        60.0,
        "--timeout",
        convert=float,
        help="code mode: wall timeout in seconds (default 60, max 600)",
    )
    out_tokens: int = flag(
        3000,
        "--out-tokens",
        convert=int,
        help="code mode: result cap in tokens (default 3000, range 256 to 20000)",
    )
    wait: float = flag(
        0,
        "--wait",
        convert=float,
        help="code mode: queue up to this many seconds behind a script already running on this device (default 0: answer busy at once; scripts on other devices of your account run in parallel)",
    )
    limit: int = flag(
        20, "--limit", convert=int, help="list: at most this many (default 20)"
    )
    all: bool = flag(
        False,
        "--all",
        action="store_true",
        help="list: also the kit's own launches (warm-up and cache builds)",
    )


def run(a: RunArgs | argparse.Namespace, host: Host) -> Result:
    if a.action not in ("show", "list"):
        raise host.Fail(
            "usage",
            "run executes scripts as you, through the installed frostline command, never as the service account or root",
            next="frostline help run",
        )
    if a.action == "list":
        rows = host._readable_runs(a.limit, a.all)
        return {
            "ok": True,
            "runs": rows,
            "count": len(rows),
            "next": "frostline run show NAME",
        }
    runs, directory, how, session = host._run_arg(a.name)
    version = host.kit_version()
    secrets = FR.gather_secrets(host.CFG, directory)
    return runs.show(
        directory,
        session,
        how,
        {"release": version.get("release"), "kit_content": version.get("kit_content")},
        "installed" if host.INSTALLED else "lab",
        str(Path(host.entry_file).resolve()),
        device=(session or {}).get("device") or host.DEVICE,
        alive=host.supervisor_alive(session) if session else None,
        scrub=lambda b: FR.scrub_bytes(b, secrets, redact_ip_email=False),
    )


RUN = Command(
    name="run",
    args_type=RunArgs,
    handler=run,
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="run sandboxed JavaScript or TypeScript next to the device (`run -c SCRIPT | -`), or inspect past runs (`run show|list`)",
    description="In a saved check, the app under test is already running. Leave its lifecycle to the caller and omit d.up, d.down, and d.relaunch.",
    examples=(
        "frostline run show --json            the last run of this device",
        "frostline run list",
        "frostline run -c 'console.log(d.look({only: \"buttons\"}))'",
        "frostline run - --timeout 60 --out-tokens 3000 < script.py",
    ),
    manifest_verbs={
        "run": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {"execute": "core"},
            "guard": {
                "device_gate": "exempt",
                "shared_box": "member",
                "stdin": True,
                "default_deadline_s": 300,
                "run_owner_check": "_run_arg / list_runs(owner=...)",
            },
            "kit": [
                "frostline.py",
                "frostline_commands/flows.py",
                "frostline_commands/host.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_mcp.py",
                "frostline_parser.py",
                "frostline_report.py",
            ],
            "policy": ["run", "free"],
            "skill": True,
        },
        "run -": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_run.format_run_human",
            "mcp": {"execute": "core"},
            "guard": {
                "device_gate": "exempt",
                "shared_box": "member",
                "stdin": True,
                "default_deadline_s": 300,
                "caller_handler": "run_as_caller",
            },
            "kit": [
                "fl.js",
                "frostline-goru",
                "frostline.py",
                "frostline_artifacts.py",
                "frostline_backend_origin.py",
                "frostline_client_main.py",
                "frostline_code_mode.py",
                "frostline_commands/flows.py",
                "frostline_commands/host.py",
                "frostline_commands/schema.py",
                "frostline_config.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_look.py",
                "frostline_lookdiff.py",
                "frostline_mcp.py",
                "frostline_mcpimg.py",
                "frostline_parser.py",
                "frostline_region_record.py",
                "frostline_report.py",
                "frostline_run.py",
                "frostline_run_session.py",
                "frostline_run_verbs.py",
                "frostline_runs.py",
                "frostline_serve.py",
                "frostline_serve_policy.py",
                "frostline_svc.py",
                "frostline_users.py",
            ],
            "policy": ["run", "free"],
            "skill": False,
            "not_in_skill": "Reference surface outside the agent quickstart.",
        },
        "run --types": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_client_main.run_as_caller",
            "mcp": {},
            "guard": {
                "device_gate": "exempt",
                "shared_box": "member",
                "stdin": True,
                "default_deadline_s": 300,
                "caller_handler": "run_as_caller",
            },
            "kit": [
                "fl.d.ts",
                "frostline.py",
                "frostline_client_main.py",
                "frostline_commands/flows.py",
                "frostline_commands/host.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_mcp.py",
                "frostline_parser.py",
                "frostline_report.py",
                "frostline_run.py",
                "frostline_run_session.py",
                "frostline_serve_policy.py",
                "frostline_svc.py",
                "frostline_users.py",
            ],
            "policy": ["run", "free"],
            "skill": False,
            "cli_only": "This route has no dedicated tool in the current MCP surface.",
            "not_in_skill": "Reference surface outside the agent quickstart.",
        },
        "run -c": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_run.format_run_human",
            "mcp": {"execute": "core"},
            "guard": {
                "device_gate": "exempt",
                "shared_box": "member",
                "stdin": True,
                "default_deadline_s": 300,
                "caller_handler": "run_as_caller",
            },
            "kit": [
                "fl.js",
                "frostline-goru",
                "frostline.py",
                "frostline_artifacts.py",
                "frostline_backend_origin.py",
                "frostline_client_main.py",
                "frostline_code_mode.py",
                "frostline_commands/flows.py",
                "frostline_commands/host.py",
                "frostline_commands/schema.py",
                "frostline_config.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_look.py",
                "frostline_lookdiff.py",
                "frostline_mcp.py",
                "frostline_mcpimg.py",
                "frostline_parser.py",
                "frostline_region_record.py",
                "frostline_report.py",
                "frostline_run.py",
                "frostline_run_session.py",
                "frostline_run_verbs.py",
                "frostline_runs.py",
                "frostline_serve.py",
                "frostline_serve_policy.py",
                "frostline_svc.py",
                "frostline_users.py",
            ],
            "policy": ["run", "free"],
            "skill": False,
            "not_in_skill": "Reference surface outside the agent quickstart.",
        },
        "run list": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "exempt",
                "shared_box": "member",
                "stdin": True,
                "default_deadline_s": 300,
                "run_owner_check": "_run_arg / list_runs(owner=...)",
            },
            "kit": [
                "frostline.py",
                "frostline_commands/flows.py",
                "frostline_commands/host.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
                "frostline_report.py",
            ],
            "policy": ["run", "free"],
            "skill": False,
            "cli_only": "Use code mode for typed device operations.",
            "not_in_skill": "Reference surface outside the agent quickstart.",
        },
        "run show": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:run app_exit/fallback",
            "mcp": {},
            "guard": {
                "device_gate": "exempt",
                "shared_box": "member",
                "stdin": True,
                "default_deadline_s": 300,
                "run_owner_check": "_run_arg / list_runs(owner=...)",
            },
            "kit": [
                "frostline.py",
                "frostline_commands/flows.py",
                "frostline_commands/host.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
                "frostline_report.py",
            ],
            "policy": ["run", "free"],
            "skill": False,
            "not_in_skill": "See the CLI help for this command.",
            "cli_only": "Use code mode for typed device operations.",
        },
    },
)


@dataclass(frozen=True, slots=True)
class ReadRunArgs:
    run: str | None = flag(None, "run")
    session: str | None = flag(None, "--session")


def read_run(a: ReadRunArgs, host: Host) -> Result:
    """Authorize an MCP continuation without loading any log text."""
    _, _, _, session = host._run_arg(a.run)
    if a.session != (session or {}).get("id"):
        raise host.Fail("permission", "The log source session changed.")
    return {"ok": True}


READ_RUN = Command(
    name="_read-run",
    args_type=ReadRunArgs,
    handler=read_run,
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary=argparse.SUPPRESS,
    examples=(),
    manifest_verbs={
        "_read-run": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 300,
            },
            "kit": [
                "frostline.py",
                "frostline_commands/flows.py",
                "frostline_commands/host.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": None,
            "skill": False,
            "cli_only": "This route has no dedicated tool in the current MCP surface.",
            "not_in_skill": "Reference surface outside the agent quickstart.",
        }
    },
)


@dataclass(frozen=True, slots=True)
class FlowArgs:
    file: str | None = flag(
        None,
        "file",
        help="a scoreboard flow (.json steps; run by the scoreboard next to it, see docs/agent/SKILL.md) or a Maestro subset flow (.yaml)",
    )
    output: str | None = flag(
        None,
        "--output",
        help="directory for screenshots and report.json (default RUN/flows/<name>-<time>; .json: scoreboard/results/flows/<time>-flow-<name>)",
    )
    dry_run: bool = flag(
        False,
        "--dry-run",
        action="store_true",
        help="check the file against the supported subset only",
    )
    failure_as: str | None = flag(None, "--failure-as", visibility=Visibility.HIDDEN)
    failure_copy: str | None = flag(
        None, "--failure-copy", visibility=Visibility.HIDDEN
    )
    observe: bool = flag(
        False, "--observe", visibility=Visibility.HIDDEN, action="store_true"
    )
    strict: bool = flag(
        False,
        "--strict",
        action="store_true",
        help=".yaml: an input step (tapOn, swipe, inputText, pressKey, back...) that leaves the screen unchanged fails the flow at that step (no effect) instead of passing; optional steps are exempt",
    )
    app: str | None = flag(
        None,
        "--app",
        help="added app name or authorized .app path; YAML cold launch requires this unless a lab default is configured (appId asserts identity)",
    )
    live: bool = flag(
        False,
        "--live",
        action="store_true",
        help=".json: run on the app that is up now (no up, no down)",
    )
    status_bar_time: str | None = flag(
        None,
        "--status-bar-time",
        convert=H.status_bar_time,
        metavar="H:MM",
        help=H.STATUS_BAR_TIME_HELP,
    )
    secrets: str | None = flag(
        None,
        "--secrets",
        help='.json: JSON {"FIXTURE.KEY": value} for the flow\'s secret steps ("-" = stdin); never printed',
    )
    no_fixtures: bool = flag(
        False,
        "--no-fixtures",
        action="store_true",
        help=".json: do not start the flow's fixtures (your own servers)",
    )
    variant: str | None = flag(
        None,
        "--variant",
        visibility=Visibility.ADVANCED,
        help="launch variant tokens; YAML applies these on cold launch and refuses changes to an active session",
    )
    env: tuple[str, ...] | None = flag(
        None,
        "-e",
        "--env",
        action="append",
        metavar="KEY=VALUE",
        help=".yaml: a ${KEY} value (Maestro -e); overrides the flow's env. Put secrets in --env-file instead (a command line is visible to other processes)",
    )
    env_file: tuple[str, ...] | None = flag(
        None,
        "--env-file",
        action="append",
        metavar="FILE",
        help=".yaml: KEY=VALUE lines from a mode-600 file of yours (secrets: never printed; redacted in the report)",
    )
    app_id: str | None = flag(
        None,
        "--app-id",
        help=".yaml: the flow's appId names this session's app (a dev build with another bundle id)",
    )
    owner_force: bool = False
    _member_app_snapshot: str | None = None


def flow(
    a: FlowArgs | argparse.Namespace, host: Host, *, inline: list[object] | None = None
) -> Result:
    cli_env = {}
    for path in getattr(a, "env_file", None) or []:
        cli_env.update(host.flow_env_file(path))
    for kv in getattr(a, "env", None) or []:
        k, sep, v = kv.partition("=")
        if not sep or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k):
            raise host.Fail("usage", "-e takes KEY=VALUE")
        cli_env[k] = v
    # Available before parsing, so YAML excerpts, metadata and all error paths share it.
    secrets = MAE.Env(cli_env).secret_values()

    def red(value: Redacted) -> Redacted:
        return MAE.redact_values(value, secrets)

    try:
        old_term = signal.signal(signal.SIGTERM, host._flow_cancel)
        try:
            return red(host._cmd_flow_loaded(a, cli_env, red, inline=inline))
        finally:
            try:
                for recorder in list(host._FLOW_RECORDERS):
                    recorder.stop()
            finally:
                signal.signal(signal.SIGTERM, old_term)
    except host.Fail as e:
        raise host.Fail(e.kind, red(e.message), **red(e.extra)) from None
    except Exception as e:
        raise host.Fail(
            "internal",
            red(str(e)),
            next="frostline report --out /tmp   (a bundle to attach)",
        ) from None


FLOW = Command(
    name="flow",
    args_type=FlowArgs,
    handler=flow,
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="run a flow: a scoreboard flow (.json, the canonical format) or a Maestro subset (.yaml)",
    examples=(
        'frostline flow flows/enteauth.json --app "Ente Auth"     its fixtures up, the app up, steps, down',
        "frostline flow flows/enteauth.json --live            the app that is up now (no up/down)",
        'frostline flow flows/x.json --app X --secrets s.json   values for {"secret": "FIXTURE.KEY"} steps (stdin: -)',
        "frostline flow flows/x.json --dry-run                check the file only",
        "frostline flow login.yaml                            a Maestro subset flow on the live session",
    ),
    manifest_verbs={
        "flow": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": None,
            },
            "kit": [
                "frostline.py",
                "frostline_commands/flows.py",
                "frostline_commands/host.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_maestro.py",
                "frostline_parser.py",
            ],
            "policy": ["flow", "busy"],
            "skill": False,
            "not_in_skill": "See the CLI help for this command.",
            "cli_only": "Use code mode for typed device operations.",
        }
    },
)


COMMANDS = (DO_COMMAND, RUN, READ_RUN, FLOW)
