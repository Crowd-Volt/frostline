"""CLI declarations and effects for logs."""

import argparse
import json
import re
import time
from dataclasses import asdict
from pathlib import Path

from frostline_report import drop_runtime_lines, js_log_matches

from .host import Host
from .schema import Result
from .specs import LOGS as LOGS
from .specs import LogsArgs as LogsArgs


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
