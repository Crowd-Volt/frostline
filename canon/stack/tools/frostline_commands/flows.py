"""CLI declarations and effects for flow execution and run inspection."""

import argparse
import re
import signal
from pathlib import Path
from typing import TypeVar

import frostline_do as DO
import frostline_maestro as MAE
import frostline_report as FR

from .host import Host
from .schema import Result
from .specs import DO_COMMAND as DO_COMMAND
from .specs import FLOW as FLOW
from .specs import READ_RUN as READ_RUN
from .specs import RUN as RUN
from .specs import DoArgs as DoArgs
from .specs import FlowArgs as FlowArgs
from .specs import ReadRunArgs as ReadRunArgs
from .specs import RunArgs as RunArgs

Redacted = TypeVar("Redacted")


def do(a: DoArgs, host: Host) -> Result:
    return DO.command(
        argparse.Namespace(only=a.only),
        host._DEV_ARG,
        lambda args, **kwargs: flow(args, host, **kwargs),
        host.Fail,
        host.FOCUSED_TAP_NOTE,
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


def read_run(a: ReadRunArgs, host: Host) -> Result:
    """Authorize an MCP continuation without loading any log text."""
    _, _, _, session = host._run_arg(a.run)
    if a.session != (session or {}).get("id"):
        raise host.Fail("permission", "The log source session changed.")
    return {"ok": True}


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
