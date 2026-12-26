#!/usr/bin/python3 -IB
"""frostline usage: what your runs used of the box, read from the core through the public CLI.

Sources, all `FROSTLINE_BIN --json` reads scoped to the caller by the core: `run list` (the runs and when they last changed),
`device list --all` (each run's device usage: time up, CPU-seconds, peak memory; live from the device's cgroup, ended from
its stop record) and `run show RUN` (the run's call count and failures). Nothing here reads a file or a cgroup itself.
"""

import argparse
import datetime
import json
import os
import re
import shlex
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

CLI_TIMEOUT_S = 60
SHOW_PARALLEL = 4  # `run show` is about 1 s each (MEASURED 12-04): four at a time, within any account's call share
DEFAULT_RUNS, MAX_RUNS = 20, 200
WINDOW = re.compile(r"(\d+)([mhd])")
BY = ("run", "device", "app")


class Failed(Exception):
    pass


def memory_pressure() -> tuple[dict[str, Any] | None, list[str]]:
    """What the account's own slice says about its devices now: the arbiter's `pressure` and the lines `frostline limits` prints for
    the memory row, from the same read; (None, []) on a personal box or with no arbiter to ask."""
    # The kit installs this as libexec/frostline/frostline-usage and runs it from an open descriptor (/proc/self/fd/N): the
    # frostline_memshare module is in the kit's stack/tools, two folders up from the resolved file (beside it in the source tree).
    here = Path(os.path.realpath(__file__))
    sys.path += [str(here.parent), str(here.parents[2] / "stack" / "tools")]
    try:
        import frostline_memshare as memshare
    except ImportError:  # a kit without the module: say so rather than show a calm box
        return None, [
            "pressure: not reported (this kit has no frostline_memshare module in stack/tools)"
        ]
    share = memshare.team_share(memshare.slot_status())
    pressure = share.get("pressure") if share else None
    return pressure, memshare.pressure_lines(pressure)


def cli(executable: str, *argv: str) -> dict[str, Any]:
    """one public CLI read with --json: its object, or Failed with what it said"""
    try:
        done = subprocess.run(
            [executable, "--json", *argv],
            capture_output=True,
            text=True,
            timeout=CLI_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Failed(f"frostline {shlex.join(argv)} did not answer: {exc}") from exc
    try:
        doc = json.loads(done.stdout)
    except ValueError:
        raise Failed(
            f"frostline {shlex.join(argv)} answered no JSON: {done.stderr.strip()[-300:]}"
        ) from None
    if not isinstance(doc, dict) or doc.get("ok") is False:
        message = (
            doc.get("message") or doc.get("error") if isinstance(doc, dict) else None
        )
        raise Failed(
            f"frostline {shlex.join(argv)} failed: {message or done.stderr.strip()[-300:]}"
        )
    return doc


def since_time(text: str, now: datetime.datetime) -> datetime.datetime:
    """--since: 90m, 24h, 7d, or an ISO date or time (UTC when it names no zone)"""
    if m := WINDOW.fullmatch(text):
        return now - datetime.timedelta(
            **{{"m": "minutes", "h": "hours", "d": "days"}[m[2]]: int(m[1])}
        )
    try:
        t = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError(
            f"--since takes 90m, 24h, 7d or an ISO time, not {text!r}"
        ) from None
    return t if t.tzinfo else t.replace(tzinfo=datetime.UTC)


def changed_time(text: object) -> datetime.datetime | None:
    try:
        return datetime.datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None


def run_rows(
    executable: str, since: datetime.datetime, runs: int
) -> list[dict[str, Any]]:
    """one row per run that changed since `since`, newest first"""
    listed = cli(executable, "run", "list", "--limit", str(runs)).get("runs") or []
    picked = [
        r
        for r in listed
        if (t := changed_time(r.get("changed"))) is not None
        and t >= since
        and not r.get("internal")
    ]
    devices = {
        d.get("run"): d
        for d in cli(executable, "device", "list", "--all").get("devices") or []
        if isinstance(d, dict)
    }

    def show(name: str) -> dict[str, Any]:
        try:
            return cli(executable, "run", "show", name)
        except Failed:
            return {}  # a run that cannot be read keeps its device usage; its calls are unknown

    with ThreadPoolExecutor(SHOW_PARALLEL) as pool:
        shown = list(pool.map(show, [r["run"] for r in picked]))
    rows = []
    for r, s in zip(picked, shown, strict=True):
        d = devices.get(r.get("path")) or {}
        usage = d.get("usage") or {}
        calls = s.get("calls") or {}
        rows.append(
            {
                "key": r["run"],
                "run": r["run"],
                "changed": r.get("changed"),
                "device": d.get("device") or s.get("device"),
                "app": app_name(d.get("app") or (s.get("app") or {}).get("name")),
                "state": d.get("state") or s.get("state"),
                "usage_source": usage.get("source"),
                "device_s": usage.get("up_s"),
                "cpu_s": usage.get("cpu_s"),
                "mem_peak_bytes": usage.get("mem_peak_bytes"),
                "calls": calls.get("count"),
                "failed": calls.get("failed"),
            }
        )
    return rows


def app_name(name: object) -> str | None:
    """one name per app: `device list` says Bark.app, `run show` says Bark"""
    return name.removesuffix(".app") if isinstance(name, str) else None


def add(a: float | None, b: float | None) -> float | None:
    return b if a is None else a if b is None else a + b


def group(
    rows: list[dict[str, Any]], by: str
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """rows summed by device or app (`run` keeps one row per run); peak memory is the largest, not a sum"""
    if by == "run":
        out = rows
    else:
        groups = {}
        for r in rows:
            key = r.get(by) or "(none)"
            g = groups.setdefault(
                key,
                {
                    "key": key,
                    "runs": 0,
                    "device_s": None,
                    "cpu_s": None,
                    "mem_peak_bytes": None,
                    "calls": None,
                    "failed": None,
                },
            )
            g["runs"] += 1
            for field in ("device_s", "cpu_s", "calls", "failed"):
                g[field] = add(g[field], r.get(field))
            if r.get("mem_peak_bytes") is not None:
                g["mem_peak_bytes"] = max(g["mem_peak_bytes"] or 0, r["mem_peak_bytes"])
        out = list(groups.values())
    total: dict[str, Any] = {
        "key": "total",
        "runs": len(rows),
        "device_s": None,
        "cpu_s": None,
        "mem_peak_bytes": None,
        "calls": None,
        "failed": None,
    }
    for r in rows:
        for field in ("device_s", "cpu_s", "calls", "failed"):
            total[field] = add(total[field], r.get(field))
        if r.get("mem_peak_bytes") is not None:
            total["mem_peak_bytes"] = max(
                total["mem_peak_bytes"] or 0, r["mem_peak_bytes"]
            )
    for r in [*out, total]:
        for field in ("device_s", "cpu_s"):
            if r.get(field) is not None:
                r[field] = round(r[field], 1)
    return out, total


def cell(value: float | None, kind: str) -> str:
    if value is None:
        return "-"
    if kind == "min":
        return f"{value / 60:.1f}"
    if kind == "gib":
        return f"{value / (1 << 30):.1f} GiB"
    return str(value)


def lines(rows: list[dict[str, Any]], total: dict[str, Any], by: str) -> list[str]:
    head = f"{by:<28} {'device-min':>10} {'cpu-s':>8} {'mem peak':>9} {'calls':>6} {'failed':>6}"
    out = [head]
    for r in [*rows, total]:
        out.append(
            f"{str(r['key'])[:28]:<28} {cell(r['device_s'], 'min'):>10} {cell(r['cpu_s'], ''):>8} "
            f"{cell(r['mem_peak_bytes'], 'gib'):>9} {cell(r['calls'], ''):>6} {cell(r['failed'], ''):>6}"
        )
    if not rows:
        out.append("no run of yours changed in this window (frostline run list)")
    return out


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="frostline usage",
        description="what your runs used of the box: device time, CPU, memory, calls",
    )
    p.add_argument(
        "--since", default="24h", help="90m, 24h, 7d, or an ISO time (default 24h)"
    )
    p.add_argument(
        "--by",
        choices=BY,
        default="run",
        help="one row per run (default), device or app",
    )
    p.add_argument(
        "--runs",
        type=int,
        default=DEFAULT_RUNS,
        help=f"read at most this many of your newest runs (default {DEFAULT_RUNS}, "
        f"at most {MAX_RUNS}; each takes about a second)",
    )
    p.add_argument(
        "--json",
        action="store_true",
        help="one JSON object: {ok, pressure, memory_pressure, since, by, rows, total} (pressure: your slice's report, memory_pressure: its lines)",
    )
    return p


def main() -> int:
    p = parser()
    args = p.parse_args()
    as_json = args.json or os.environ.get("FROSTLINE_JSON") == "1"
    executable = os.environ.get("FROSTLINE_BIN", "")
    if not Path(executable).is_absolute() or not os.access(executable, os.X_OK):
        p.error(
            "FROSTLINE_BIN must be an absolute path to the public frostline executable"
        )
    if not 1 <= args.runs <= MAX_RUNS:
        p.error(f"--runs must be between 1 and {MAX_RUNS}")
    now = datetime.datetime.now(datetime.UTC)
    try:
        since = since_time(args.since, now)
    except ValueError as exc:
        p.error(str(exc))
    try:
        rows, total = group(run_rows(executable, since, args.runs), args.by)
    except Failed as exc:
        if as_json:
            print(json.dumps({"ok": False, "error": "failed", "message": str(exc)}))
        else:
            print(f"frostline usage: {exc}", file=sys.stderr)
        return 1
    pressure, pressure_lines = memory_pressure()
    if as_json:
        print(
            json.dumps(
                {
                    "ok": True,
                    "pressure": pressure,
                    "memory_pressure": pressure_lines,
                    "since": since.astimezone(datetime.UTC).strftime(
                        "%Y-%m-%dT%H:%M:%SZ"
                    ),
                    "by": args.by,
                    "rows": rows,
                    "total": total,
                }
            )
        )
    else:
        print("\n".join([*lines(rows, total, args.by), *pressure_lines]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
