#!/usr/bin/env python3
"""profile_try.py ProfileTry.app [--device NAME] [--rounds N]: does `device profile` tell the truth? On a machine with Frostline.

The app (ProfileTry/, built with `flb build`) has three functions whose work stands 6 : 3 : 1, adds up the time each took by its own clock and
writes the sums to its log. Checked, each with a line and a word:
  nothing        an app at rest: no function of it is named
  the shares     each function's share of the three within 5 points of the app's own clock, in the order 60, 30, 10
  the file       --out holds the same three, in the form that flame graph tools read
  two stalls     200 ms of computing and 200 ms of sleep on the main thread: both found, in the right function, and which one waited
  one at a time  a second start is refused, status says that one runs, a relaunch ends it
  short threads  some hundred threads a second begin and end for a minute while it looks 250 times a second: afterwards the app is the same process
                 and answers, and the profile has all of the CPU time, also of the threads that nobody met
  the price      how much longer the same work takes the app while it is looked at (--rounds stretches of 8 s with and without, by turns)
Exit 0 when all hold (the price is told, not judged). It starts and ends the device NAME (profile-try), and touches no other."""

import argparse
import itertools
import json
import re
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

THREE = ("sixty()", "thirty()", "ten()")
wrong = []


def frostline(device: str, *words: str) -> dict:
    done = subprocess.run(["frostline", "--device", device, *words, "--json"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=200)
    try:
        return json.loads(done.stdout.strip().splitlines()[-1])
    except (IndexError, ValueError):
        return {"ok": False, "message": (done.stdout + done.stderr)[-400:]}


def check(what: str, holds: object, **seen: object) -> None:
    print(("right  " if holds else "WRONG  ") + what, json.dumps(seen)[:700], flush=True)
    if not holds:
        wrong.append(what)


def sums(device: str) -> list[list[float]]:
    """The app's own sums from its log, a line for every 40 turns, the oldest first."""
    text = json.dumps(frostline(device, "logs", "--native", "--all", "--grep", "PROFILETRY took"))
    return sorted([float(x) for x in line] for line in set(re.findall(r"PROFILETRY took ([\d.]+) ([\d.]+) ([\d.]+)", text)))


def took(device: str) -> list[float]:
    return (sums(device) or [[0.0, 0.0, 0.0]])[-1]


def parts(numbers: list[float]) -> list[float]:
    return [round(100 * x / (sum(numbers) or 1), 1) for x in numbers]


def main() -> int:
    ask = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ask.add_argument("app")
    ask.add_argument("--device", default="profile-try")
    ask.add_argument("--rounds", type=int, default=4)
    args = ask.parse_args()

    def phone(*words: str) -> dict:
        return frostline(args.device, *words)

    try:
        up = phone("up", args.app, "--minutes", "20")
        check("the app is up", up.get("ok"), message=up.get("message"))
        rest = phone("device", "profile", "3")
        check("nothing: no function is named", rest.get("ok") and not rest["functions"], **{k: rest.get(k) for k in ("cpu_seconds", "looks", "functions", "message")})

        phone("tap", "Work")
        phone("wait", "Stop", "--timeout", "10")
        time.sleep(4)
        before = took(args.device)
        folded = Path(tempfile.mkdtemp(prefix="profile-try-")) / "app.folded"
        work = phone("device", "profile", "40", "--out", str(folded))  # some 800 looks: a share is then right to 2 points, three times of four
        time.sleep(2)
        clock = parts([b - a for a, b in zip(before, took(args.device), strict=True)])
        by = {f["name"]: f["itself"] for f in work.get("functions") or []}
        mine = parts([by.get(name, 0.0) for name in THREE])
        check("the shares", all(abs(a - b) <= 5 for a, b in zip(mine, clock, strict=True)) and mine == sorted(mine, reverse=True) and mine[2] > 0,
              profile=mine, app_clock=clock, looks=work.get("looks"), cpu_seconds=work.get("cpu_seconds"), message=work.get("message"), notes=work.get("notes"))
        text = folded.read_text() if folded.exists() else ""
        check("the file", all(name in text for name in THREE) and all(re.fullmatch(r".+ \d+", line) for line in text.splitlines()), lines=len(text.splitlines()))

        phone("tap", "Stop")
        begun = phone("device", "profile", "start")
        again = phone("device", "profile", "start")
        check("one at a time", begun.get("ok") and again.get("error") == "busy" and phone("device", "profile", "status").get("running"), second=again.get("message"))
        phone("tap", "Hold busy")
        time.sleep(1.5)
        phone("tap", "Hold asleep")
        time.sleep(1.5)
        held = phone("device", "profile", "stop")
        seen = [(s.get("in"), s["waits"], s["ms"]) for s in held.get("stalls") or []]
        check("two stalls", any(s[0] == "busyStall()" and not s[1] and 190 <= s[2] <= 400 for s in seen)
              and any(s[0] == "sleepingStall()" and s[1] and 190 <= s[2] <= 400 for s in seen), stalls=seen, message=held.get("message"))
        phone("device", "profile", "start")
        phone("relaunch")
        check("a relaunch ends it", phone("device", "profile", "stop").get("error") == "not-found")

        def born() -> tuple[int, set[str]]:
            text = json.dumps(phone("logs", "--native", "--all", "--grep", "PROFILETRY born"))
            return max([int(x) for x in re.findall(r"PROFILETRY born (\d+)", text)] or [0]), set(re.findall(r"ProfileTry\[(\d+)", text))

        phone("tap", "Short threads")
        phone("wait", "No more threads", "--timeout", "10")
        first = born()[0]
        many = phone("device", "profile", "60", "--rate", "250")
        last, processes = born()
        phone("tap", "No more threads")
        alive = phone("wait", "Short threads", "--timeout", "10")
        by = {f["name"]: f["itself"] for f in many.get("functions") or []}
        check("short threads", many.get("ok") and alive.get("ok") and len(processes) <= 1 and last - first >= 6000 and many["cpu_seconds"] > 5
              and sum(by.values()) <= 100.5 and "never met" in " ".join(many.get("notes") or []) and many["looks"] <= 250 * 62, threads=last - first, processes=sorted(processes),
              itself=dict(itertools.islice(by.items(), 6)), alive=alive.get("message"), **{k: many.get(k) for k in ("looks", "cpu_seconds", "notes", "message")})

        phone("tap", "Work")
        phone("wait", "Stop", "--timeout", "10")
        time.sleep(4)
        cost: dict[str, list[float]] = {"with": [], "without": []}
        for n in range(args.rounds):
            for arm in ("with", "without") if n % 2 == 0 else ("without", "with"):
                start = sum(took(args.device))
                if arm == "with":
                    phone("device", "profile", "8")
                else:
                    time.sleep(8.5)
                inside = [x for x in map(sum, sums(args.device)) if x > start]  # the stretch before the first of them began outside
                cost[arm] += [b - a for a, b in itertools.pairwise(inside)]
        if all(cost.values()):
            a, b = (statistics.median(cost[arm]) for arm in ("with", "without"))
            print("price  40 turns of the work take %.0f ms while it is looked at, %.0f ms without (%+.1f in 100):" % (a, b, 100 * a / b - 100), json.dumps({k: [round(x) for x in v] for k, v in cost.items()}))
    finally:
        phone("down", "--wait", "--no-refill")
    print("RESULT", "right" if not wrong else "wrong: " + ", ".join(wrong))
    return bool(wrong)


if __name__ == "__main__":
    sys.exit(main())
