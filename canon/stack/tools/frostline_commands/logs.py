"""CLI declarations and effects for logs."""

import argparse
import json
import re
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from frostline_report import drop_runtime_lines, js_log_matches

from .host import Host
from .schema import Command, Result, Route, Visibility, flag


@dataclass(frozen=True, slots=True)
class LogsArgs:
    js: bool = flag(False, "--js", group="source", action="store_true")
    native: bool = flag(
        False,
        "--native",
        group="source",
        action="store_true",
        help="the app process stderr: the app's own lines (NSLog, print, crashes); --all adds the runtime's",
    )
    app_stdout: bool = flag(
        False,
        "--app-stdout",
        group="source",
        action="store_true",
        help="the app process stdout",
    )
    launcher: bool = flag(
        False,
        "--launcher",
        group="source",
        action="store_true",
        help="what the launcher wrote for the run (run-sh.log)",
    )
    service: str | None = flag(
        None,
        "--service",
        group="source",
        metavar="NAME",
        help="a device service's stderr; `--service list` names the ones this run has",
    )
    run: str | None = flag(
        None,
        "--run",
        metavar="NAME",
        help="read a run record instead of the live session: last, or a run name (frostline run list). Lines are scrubbed of secrets",
    )
    all: bool = flag(
        False,
        "--all",
        action="store_true",
        help="--native: also the runtime's own lines (frostline-*, linux-display, darling:, FLIndiumMetal, unimplemented syscalls, the write guard, objc duplicates inside the runtime), hidden by default",
    )
    since: float | None = flag(
        None, "--since", convert=float, help="js only: the last S seconds"
    )
    cursor: int | None = flag(
        None, "--cursor", convert=int, help="byte offset from a previous call"
    )
    broker_window: str | None = flag(
        None, "--broker-window", visibility=Visibility.HIDDEN
    )
    tail: int | None = flag(
        None,
        "--tail",
        convert=int,
        help="the last N lines (N matches with --grep), read back from the end of the whole file",
    )
    head: int | None = flag(
        None,
        "--head",
        convert=int,
        help="with --run: the first N lines (N matches with --grep) instead of the last",
    )
    grep: str | None = flag(
        None,
        "--grep",
        help='a Python regular expression (a|b for "a or b"). With --run the whole file is searched and the answer '
        "says how many lines matched (matches) and how many it does not show (not_shown)",
    )
    level: str | None = flag(
        None,
        "--level",
        choices=["trace", "info", "warn", "error", "fatal"],
        help="js only: this level and above (L4-0170; boundary-caught React Native errors are error)",
    )


def logs(a: LogsArgs | argparse.Namespace, host: Host) -> Result:
    broker_window = getattr(a, "broker_window", None)
    if broker_window is not None:
        host.CALL["argv"] = ["logs"]
    if (
        getattr(a, "run", None)
        or getattr(a, "service", None)
        or getattr(a, "launcher", False)
    ):
        if broker_window is not None:
            raise host.Fail("usage", "bounded logs read only the selected device")
        return host._logs_of_run(a)
    s = host.live_session(need_ready=False)
    if not s.get("frames"):
        raise host.Fail(
            "no-session", "session has no launch prefix yet", state=s.get("state")
        )
    if a.native or a.app_stdout:
        if not s.get("app_run"):
            raise host.Fail("no-session", "app run directory not known yet")
        path = Path(s["app_run"]) / ("stdout.log" if a.app_stdout else "stderr.log")
    else:
        path = host.frames(s) / "frostline-js-console.log"
    if broker_window is not None:
        source = "native" if a.native else "app-stdout" if a.app_stdout else "js"
        from frostline_run import broker_logs

        args = argparse.Namespace(**asdict(a)) if isinstance(a, LogsArgs) else a
        return broker_logs(args, path, source, host.CFG, host.js_log_line, host.Fail)
    try:
        size = path.stat().st_size
    except OSError:
        out = {
            "ok": True,
            "source": str(path),
            "lines": [],
            "cursor": 0,
            "read_source": host._log_source(s.get("run"), s),
        }
        if not (
            a.native or a.app_stdout
        ):  # lab 5 r19: an app that never ran JavaScript has no console file, and that is when
            out["lines"] = host._logs_metro_rows(s, a)  # the Metro side matters most
            out["count"] = len(out["lines"])
            host._logs_on_screen(s, out)
        return out
    js = not (a.native or a.app_stdout)
    pattern = a.grep
    rx = re.compile(pattern) if pattern else None
    import frostline_report as FR

    known = FR.gather_secrets(host.CFG, None)
    sc = None
    if not js:  # the live device's app logs leave through the same scrubber as logs --run; --grep sees the scrubbed text

        def sc(line: str) -> str:
            return FR.scrub_bytes(
                line.encode("utf-8", "replace"), known, redact_ip_email=False
            ).decode("utf-8", "replace")

    hide, hidden = bool(a.native and not a.grep and not getattr(a, "all", False)), [0]
    if a.cursor is None and a.tail and not (js and a.since is not None):
        # L4-0141: --tail N reads back from the end until N lines (N matches with --grep) are found. It used to read only the
        # last 1 MiB, so an app's own lines earlier in a busy stderr.log were cut (MEASURED: 15,628 lines returned, none from
        # the app, while the named file had 19,340 lines, 291 of them the app's).
        def keep(line: str) -> bool:
            if js:
                try:
                    row = json.loads(line)
                    return (
                        isinstance(row, dict)
                        and row.get("kind") != "http-origin"
                        and (not rx or js_log_matches(rx, host.js_log_line(row, known)))
                    )
                except ValueError:
                    return False
            elif sc:
                line = sc(line)
            if hide and host.RUNTIME_LINE.match(line):
                hidden[0] += 1  # DOGFOOD-1 #15: left out before --tail counts its lines
                return False
            return not rx or bool(rx.search(line))

        lines, start, end, truncated = host.read_log_tail(path, size, a.tail, keep)
    else:
        lines, start, end = host.read_log_window(path, size, a.cursor)
        truncated = start > 0 and a.cursor is None
    if sc:
        import frostline_runs as FRU

        lines = FRU.collapse_pem(
            [sc(line) for line in lines]
        )  # a private key block is one <redacted> line
    if not (a.native or a.app_stdout):
        rows = []
        for line in lines:
            try:
                row = json.loads(line)
                if isinstance(row, dict) and row.get("kind") != "http-origin":
                    rows.append(row)
            except ValueError:
                continue
        if a.since is not None:
            cut = time.time() - a.since
            rows = [r for r in rows if (r.get("t") or 0) >= cut]
        lines = [host.js_log_line(r, known) for r in rows]
        ev = host._logs_metro_rows(
            s, a, filtered=False
        )  # lab 5 r19 (DJ audit L5-2): the Metro side of the bundle load, in time order
        if ev:
            lines = sorted(lines + ev, key=lambda r: r.get("t") or 0)
        if getattr(a, "level", None):
            rank = {v: k for k, v in host.JS_LEVELS.items()}
            lines = [
                line for line in lines if rank.get(line["level"], -1) >= rank[a.level]
            ]
    if rx:
        lines = (
            [line for line in lines if js_log_matches(rx, line)]
            if js
            else [line for line in lines if rx.search(line)]
        )
    if a.tail:
        lines = lines[-a.tail :]
    # L4-0141: say when the view starts after the file's start, so a caller never takes a window for the whole log
    out = {
        "ok": True,
        "source": "app-stdout" if a.app_stdout else "native" if a.native else "js",
        "path": str(path),
        "cursor": end,
        "count": len(lines),
        "read_source": host._log_source(s.get("run"), s),
        "start": start,
        "size": size,
        "truncated": truncated,
        "lines": lines,
    }
    if js:
        host._logs_on_screen(s, out)
    if rx:  # wishlist (lab 5): one stated dialect, and the usual slip named when nothing matched
        out["pattern"] = (
            "Python regular expression (alternation is a|b; \\| is a literal bar)"
        )
        if not lines and pattern and "\\|" in pattern:
            out["note"] = (
                'no line matched. This pattern has \\| in it, which here means a literal "|": for "a or b" write a|b'
            )
    if hide:  # DOGFOOD-1 #15 (a --cursor read is filtered here; a --tail read was filtered while reading)
        out = drop_runtime_lines(out, host.RUNTIME_LINE)
        if hidden[0]:
            out["runtime_lines_hidden"] = out.get("runtime_lines_hidden", 0) + hidden[0]
            out["note"] = (
                f"{int(out['runtime_lines_hidden']):d} runtime lines (frostline-*, linux-display, darling: and their dumps) were skipped: --all shows them, --grep RE searches them"
            )
    return out


LOGS = Command(
    name="logs",
    args_type=LogsArgs,
    handler=logs,
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    examples=("frostline logs --native --tail 40", "frostline logs --grep Error"),
    manifest_verbs={
        "logs": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 60,
                "control_lease": False,
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/logs.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
                "frostline_report.py",
                "frostline_run.py",
                "frostline_runs.py",
            ],
            "policy": ["logs", "free"],
            "skill": True,
            "cli_only": "Use code mode for typed device operations.",
        }
    },
)


COMMANDS = (LOGS,)
