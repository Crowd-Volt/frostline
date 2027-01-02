#!/usr/bin/env python3
"""memory_try.py MemoryTry.app [--device NAME]: does `device memory` tell the truth? On a machine with Frostline.

The app (MemoryTry/, built with `flb build`) has a button for each way to lose an object, and one that makes 20 kinds of objects which are held in
one odd place each (a packed cache, a closure that waits, a thread's own memory, ...). Checked, each with a line and a word:
  nothing        a fresh app has lost nothing of its own
  planted        nine kinds in the right number, and the ring of five of them by the names of its properties
  odd            none of the 20 kinds is called lost, and all are there
  who            an object in a dictionary: the way leads up to the global that holds it
  rounds         a page that a timer still holds: one more after each round, not called lost, and the function that made it
  a warning is no round     between the second and the third of them
  hurry          ten looks while some hundred threads a second begin and end: the app goes on, and nothing of it is called lost that was not before
  stop alone     `stop` without a `start` is refused, and the app did not stand still for it
  held clock     while `frame freeze` holds the app's clock a look answers, and `frame step` and `frame resume` still work
  large          blocks that take longer than an app may stand still: the look is given up, and the app, which closes them at once, goes on
  a warning      a cache of 20 MB that empties itself at a memory warning: so much is given back
  the app        ten looks more, then ten taps, all answered; how long it stood still at a look
Exit 0 when all hold. It starts and ends the device NAME (memory-try), and touches no other."""

import argparse
import json
import subprocess
import sys
import time

# button, how often it is tapped, the type it loses, the properties its ring goes through
PLANTED = (
    ("Ring", 3, "RingLeft", {"right", "left"}),
    ("Closure", 2, "SelfHolder", {"action"}),
    ("Combine", 2, "Subscriber", set()),
    ("Controller", 1, "LostPage", {"helper", "delegate"}),
    ("View", 2, "LostView", set()),
    ("Given", 4, "GivenAway", set()),
    ("Watched", 1, "WatchedRing", {"me"}),
    ("Watched", 0, "WatchedPage", {"me"}),
)
ODD = set(
    "Delegate InEnum Indirect Associated InMap InBlock InTask OnStack InTimer Cached ThreadLocal InRawMemory InThreadDictionary InAny InCache InScript InSource InGroup InSuspended BesideClosed".split()
)
wrong = []


def check(what: str, holds: object, **seen: object) -> None:
    print(("right  " if holds else "WRONG  ") + what, json.dumps(seen)[:900], flush=True)
    if not holds:
        wrong.append(what)


def main() -> int:
    ask = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ask.add_argument("app")
    ask.add_argument("--device", default="memory-try")
    args = ask.parse_args()

    def phone(*words: str) -> dict:
        done = subprocess.run(["frostline", "--device", args.device, *words, "--json"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=200)
        try:
            return json.loads(done.stdout.strip().splitlines()[-1])
        except (IndexError, ValueError):
            return {"ok": False, "message": (done.stdout + done.stderr)[-400:]}

    def memory(*words: str) -> dict:
        got = phone("device", "memory", *words)
        if not got.get("ok"):
            check("device memory " + " ".join(words), False, message=got.get("message"))
        return got

    def named(got: dict, kind: str) -> list[dict]:
        return [x for x in got.get("lost") or [] if kind == x["type"] or kind in (x.get("with") or {})]

    try:
        up = phone("up", args.app, "--minutes", "15")
        check("the app is up", up.get("ok"), message=up.get("message"))
        first = memory()
        check("nothing", first.get("ok") and not first["lost"], lost=first.get("lost"), bytes=first.get("bytes"), blocks=first.get("blocks"), stood=first.get("stood_still_ms"), notes=first.get("notes"))

        for button, times, _, _ in PLANTED:
            for _ in range(times):
                phone("tap", button)
        planted = memory()
        for button, _, kind, through in PLANTED:
            count = next(n for b, n, _, _ in PLANTED if b == button)
            found = named(planted, kind)
            ring = {step.split(".")[-1] for x in found for step in x.get("ring") or []}
            whole = sum(x["count"] for x in found) == count
            held = [] if whole else memory("--who", kind).get("holders")  # one that is not lost is held: say by what
            check("planted: " + kind, whole and through <= ring, want=count, found=found, held=held)
        known = {kind for _, _, kind, _ in PLANTED} | {"RingRight", "LostHelper"}
        strange = [x["type"] for x in planted.get("lost") or [] if not ({x["type"], *(x.get("with") or {})} & known)]
        check("planted: nothing else of the app is called lost", not strange, strange=strange)

        phone("tap", "Odd")
        odd = memory()
        lost = {t for x in odd.get("lost") or [] for t in (x["type"], *(x.get("with") or {})) if t.startswith("Odd")}
        there = {x["type"].removeprefix("Odd") for x in odd.get("own") or []}
        check("odd", lost == {"OddAssigned"} and there >= ODD, called_lost=sorted(lost), missing=sorted(ODD - there))

        who = memory("--who", "OddCached")
        ways = who.get("holders") or []
        check("who", ways and "cache" in ways[0]["begins"], holders=ways)

        memory("start")
        for n in range(4):
            phone("tap", "Page")
            last = memory(*(("stop",) if n == 3 else ()))
            if n == 1:
                between = memory("warn")
        stayed = {x["type"]: x for x in last.get("stayed") or []}
        page = stayed.get("ClosedPage") or {}
        check("a warning is no round", between.get("ok") and "rounds" not in between and last.get("rounds") == 4, between=between.get("rounds"), rounds=last.get("rounds"))
        check("rounds", page.get("counts") == [0, 1, 2, 3, 4] and any("ClosedPage" in f or "body" in f for f in page.get("made") or []) and not named(last, "ClosedPage"),
              stayed=stayed, rounds=last.get("rounds"))

        phone("tap", "Hurry")
        before = {x["type"] for x in memory().get("lost") or []}
        looks = [memory() for _ in range(10)]
        new = sorted({x["type"] for got in looks for x in got.get("lost") or []} - before)
        phone("tap", "Hurry")
        check("hurry", all(got.get("ok") for got in looks) and not new, new=new, stood_still_ms=[got.get("stood_still_ms") for got in looks])

        alone = phone("device", "memory", "stop")
        check("stop alone", alone.get("error") == "not-found", error=alone.get("error"), message=alone.get("message"))

        frozen, began = phone("frame", "freeze"), time.monotonic()
        looked, took = phone("device", "memory"), time.monotonic() - began
        step, resumed = phone("frame", "step", "3"), phone("frame", "resume")
        check("held clock", frozen.get("ok") and looked.get("ok") and took < 20 and step.get("ok") and resumed.get("ok") and phone("tap", "Given").get("ok"),
              seconds=round(took, 1), stood=looked.get("stood_still_ms"), said=[x.get("message") for x in (frozen, looked, step, resumed)])

        before = memory("warn").get("given_back")
        phone("tap", "Pictures")
        given = memory("warn").get("given_back")
        check("a memory warning", before is not None and before < 2_000_000 and 19_000_000 < (given or 0) < 22_000_000, with_nothing_to_give=before, with_20_MB=given)

        stood = [memory().get("stood_still_ms") for _ in range(10)]
        answered = sum(bool(phone("tap", ("Ring", "Given")[n % 2]).get("ok")) for n in range(10))
        check("the app", answered == 10, answered=answered, stood_still_ms=stood)

        made, began = phone("tap", "Large"), time.monotonic()      # the last: on a build with the fault the app is gone after it
        given_up, took = phone("device", "memory"), time.monotonic() - began
        after = phone("tap", "Given")
        check("large", made.get("ok") and given_up.get("error") == "timeout" and after.get("ok"), seconds=round(took, 1), error=given_up.get("error"),
              message=given_up.get("message"), then=after.get("message"))
    finally:
        phone("down", "--wait", "--no-refill")
    print("RESULT", "right" if not wrong else "wrong: " + ", ".join(wrong))
    return bool(wrong)


if __name__ == "__main__":
    sys.exit(main())
