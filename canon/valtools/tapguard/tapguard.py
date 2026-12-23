#!/usr/bin/env python3
"""tapguard.py: does `frostline tap LABEL`, sent twice without a pause, press a button too often or land on the page that has just come?

  tapguard.py safety TapGuard.app OUT [--devices 4] [--tries 50] [--rows uikit/page-150,swiftui/page-any] [--plain] [--ledger 0]
  tapguard.py judge OUT              the table again, from the files of a run
  tapguard.py speed TapGuard.app     ms a tap: the same button, two buttons in turn, one tap a second

The app (app/, UIKit and SwiftUI) writes every finger and every press as a line of JSON, so the truth is the app's and not the reply's. A
row is KIT/NAME: `page-150` opens a page 150 ms after the press, `page-any` 0 to 599 ms after it, another delay every round and the same
ones in every run. Compare two builds with the same app, rows, tries and devices, in turns, and once more with every CPU busy.
Each try waits CALM seconds after its row is opened: what the app does to open it would count as work of its own (press_ledger.h).
"""

import argparse
import collections
import json
import queue
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PORT = 18150  # Late.port in Core.swift
CALM = 2.3
DELAYS = ("0", "50", "150", "400", "1000", "any")
BOTH = (
    *(f"page-{d}" for d in DELAYS),
    *(f"{kind}-{d}" for kind in ("sheet", "task", "net") for d in ("150", "any")),
    *("alert-150", "anim-150", "buy-moves-0", "buy-moves-100", "buy-gone-0", "buy-gone-100"),
    *("buy-label-0", "buy-label-100", "list-shifts-100", "behind", "double", "text", "keypad", "untouched"),
)
ROWS = [f"{kit}/{row}" for row in BOTH for kit in ("uikit", "swiftui")]
ROWS += [f"uikit/{row}-150" for row in ("timer", "queue", "thread", "flag", "gcdflag")] + ["swiftui/taskid-150"]
FIRST = {"buy": "Buy", "list": "Item 3", "keypad": "1", "double": "Photo", "text": "Name", "behind": "Show"}
SECOND = FIRST | {"keypad": "2", "behind": "Open"}
COLUMNS = ("tries", "not opened", "none", "twice", "new page", "early", "wrong", "double", "refused")


def frostline(*args: str, device: str) -> tuple[int, dict]:
    done = subprocess.run(["frostline", *args, "--device", device], capture_output=True, text=True, timeout=120, check=False)
    try:
        return done.returncode, json.loads(done.stdout)
    except ValueError:
        return done.returncode, {}


class Slow(BaseHTTPRequestHandler):
    """GET /MS answers after MS milliseconds: the server of the rows `net`."""

    protocol_version = "HTTP/1.1"

    def do_GET(self) -> None:
        time.sleep(min(5000, int(self.path[1:] or 0)) / 1000)
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *_: object) -> None:
        pass


def start(app: str, device: str, ledger: str | None = None) -> None:
    extra = []
    if ledger is not None:
        secrets = Path.cwd() / f".{device}-ledger.json"
        secrets.touch(mode=0o600)
        secrets.write_text(json.dumps({"ledger": ledger}))
        extra = ["--secrets", str(secrets), "--secret-env", "FROSTLINE_PRESS_LEDGER=ledger"]
    code, said = frostline("up", app, "--minutes", "600", *extra, device=device)
    if code:
        sys.exit(f"{device} did not start: {json.dumps(said)[:400]}")


def one_try(device: str, number: int, round_: int, row: str, plain: bool) -> dict:
    kit, name = row.split("/")
    kind = name.split("-")[0]
    if name.endswith("-any"):
        name = f"{name[:-3]}{round_ * 371 % 600}"
    said = "Finger" if kind in ("double", "text") else "Pressed"

    def shown(count: int) -> list[str]:
        return [] if plain else ["--expect-visible", f"{said} {count}", "--expect-timeout", "1.5"]

    opened, _ = frostline("device", "open-url", f"tapguard://{kit}/{name}/{number}", device=device)
    ready, _ = frostline("wait", f"Ready {number}", "--timeout", "8", device=device)
    time.sleep(CALM)
    frostline("tap", FIRST.get(kind, "Open"), *shown(1), device=device)
    code, reply = frostline("tap", SECOND.get(kind, "Open"), *shown(2), device=device)
    time.sleep(1.3)
    return {"try": number, "row": row, "device": device, "opened": not opened and not ready, "second": code, "error": reply.get("error")}


def app_lines(device: str) -> list[str]:
    lines: list[str] = []
    cursor = -1
    while True:
        _, page = frostline("logs", "--native", "--grep", "tapguard", "--cursor", str(max(cursor, 0)), device=device)
        if page.get("cursor", cursor) <= cursor:
            return lines
        cursor = page["cursor"]
        lines += [line for line in page.get("lines", []) if "tapguard {" in line]


def safety(a: argparse.Namespace) -> None:
    out = Path(a.out)
    out.mkdir(parents=True)
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Slow)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    devices = [f"tapguard-{n + 1}" for n in range(a.devices)]
    for device in devices:
        start(a.app, device, a.ledger)
    work: queue.Queue = queue.Queue()
    for round_ in range(a.tries):  # the rows in turn: a change of load meets all of them
        for row in a.rows.split(",") if a.rows else ROWS:
            work.put((work.qsize() + 1, round_, row))
    lock = threading.Lock()

    def drive(device: str) -> None:
        while True:
            try:
                number, round_, row = work.get_nowait()
            except queue.Empty:
                return
            done = one_try(device, number, round_, row, a.plain)
            with lock, (out / "tries.jsonl").open("a") as f:
                f.write(json.dumps(done) + "\n")

    drivers = [threading.Thread(target=drive, args=(device,)) for device in devices]
    for driver in drivers:
        driver.start()
    for driver in drivers:
        driver.join()
    for device in devices:
        (out / f"{device}.log").write_text("\n".join(app_lines(device)) + "\n")
        frostline("down", device=device)
    judge(a)


def verdict(kind: str, events: list[dict]) -> dict[str, bool]:
    """What went wrong in one try, by the app's own lines."""
    presses = [e for e in events if e["ev"] == "press"]
    fingers = [e for e in events if e["ev"] == "down"]
    double = any(e["ev"] in ("double", "selected") for e in events)
    if kind == "keypad":
        return {"double": double, "wrong": [p["what"] for p in presses] != ["1", "2"]}
    if kind in ("double", "text"):
        return {"double": double, "none": not fingers}
    first = FIRST.get(kind, "Open")
    if kind == "list":  # the same row may be pressed twice, another one may not
        return {"none": not presses, "wrong": any(p["what"] != first for p in presses)}
    mine = [p for p in presses if p["what"] == ("Open" if kind == "behind" else first)]
    return {
        "none": not any(e["ev"] == "show" for e in events) if kind == "behind" else not presses and kind != "untouched",
        "twice": len(mine) > (0 if kind == "behind" else 1) and kind != "untouched",
        "new page": any(p["what"] in ("Delete", "Sell") for p in presses),
        "early": any(p["pending"] for p in presses),  # what an earlier press had started was not on the screen yet
    }


def judge(a: argparse.Namespace) -> None:
    out = Path(a.out)
    events = collections.defaultdict(list)
    for log in out.glob("*.log"):
        for line in log.read_text(errors="replace").splitlines():
            if "tapguard {" in line:
                event = json.loads(line[line.index("tapguard {") + 9 :])
                events[log.stem, event["try"]].append(event)
    rows: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for line in (out / "tries.jsonl").read_text().splitlines():
        done = json.loads(line)
        count, seen = rows[done["row"]], events[done["device"], done["try"]]
        count["tries"] += 1
        if not done["opened"] or not seen:
            count["not opened"] += 1
            continue
        count["refused"] += done["second"] != 0
        count.update(what for what, bad in verdict(done["row"].split("/")[1].split("-")[0], seen).items() if bad)
    table = [f"{'row':24}" + "".join(f"{c:>12}" for c in COLUMNS)]
    table += [f"{row:24}" + "".join(f"{rows[row][c]:>12}" for c in COLUMNS) for row in sorted(rows)]
    (out / "table.txt").write_text("\n".join(table) + "\n")
    print("\n".join(table))


def speed(a: argparse.Namespace) -> None:
    device = "tapguard-1"
    start(a.app, device, a.ledger)
    for number, (kit, row, taps) in enumerate([(k, *r) for k in ("uikit", "swiftui") for r in (("same", 31), ("turn", 31), ("calm", 15))] * 2):
        frostline("device", "open-url", f"tapguard://{kit}/count/{number}", device=device)
        frostline("wait", f"Ready {number}", "--timeout", "8", device=device)
        time.sleep(CALM)
        total, took = 0, []
        for tap in range(taps):
            label, step = ("Take", -1) if row == "turn" and tap % 2 else ("Add", 1)
            total += step
            began = time.monotonic()
            code, reply = frostline("tap", label, "--expect-visible", f"Total {total}", device=device)
            took.append((time.monotonic() - began) * 1000)
            if code:
                sys.exit(f"tap {tap} of {kit} {row}: {json.dumps(reply)[:300]}")
            if row == "calm":
                time.sleep(max(0.0, 1 - (time.monotonic() - began)))
        rest = sorted(took[1:])  # the first one follows a still screen
        print(f"{kit:8} {row:5} middle {rest[len(rest) // 2]:5.0f} ms, slowest tenth {rest[int(len(rest) * 0.9)]:5.0f} ms, {len(rest)} taps", flush=True)
    frostline("down", device=device)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    verbs = parser.add_subparsers(required=True)
    one = verbs.add_parser("safety")
    one.add_argument("app")
    one.add_argument("out")
    one.add_argument("--devices", type=int, default=4)
    one.add_argument("--tries", type=int, default=50)
    one.add_argument("--rows")
    one.add_argument("--plain", action="store_true", help="no --expect-visible: the second tap waits for the first one's settling")
    one.add_argument("--ledger", help="FROSTLINE_PRESS_LEDGER in the app: 0 switches the ledger off")
    one.set_defaults(run=safety)
    two = verbs.add_parser("judge")
    two.add_argument("out")
    two.set_defaults(run=judge)
    three = verbs.add_parser("speed")
    three.add_argument("app")
    three.add_argument("--ledger")
    three.set_defaults(run=speed)
    a = parser.parse_args()
    a.run(a)


if __name__ == "__main__":
    main()
