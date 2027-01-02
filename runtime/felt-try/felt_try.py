#!/usr/bin/env python3
"""felt_try.py FeltTry.app [--device NAME]: does `device haptics` hear what an app lets a person feel? On a machine with Frostline.

The app (FeltTry/, built with `flb build`) has a button for each kind. Checked, each with a line:
  the first    the first question hears nothing and says that it begins
  each button  an impact with a weight and half the force, a heavy one, a success, a selection, SwiftUI's warning, a vibration: one each, in this order
  the times    the newest is the last, and no older than the call
  after it     the app is ready
Exit 0 when all hold. It starts and ends the device NAME (felt-try), and touches no other."""

import argparse
import json
import subprocess
import sys

wrong = []
WANT = {"Impact": ("impact", "rigid", 0.5), "Heavy": ("impact", "heavy", 1), "Success": ("notification", "success", None), "Selection": ("selection", None, None),
        "SwiftUI": ("notification", "warning", None), "Vibrate": ("vibration", None, None)}


def check(what: str, holds: object, **seen: object) -> None:
    print(("right  " if holds else "WRONG  ") + what, json.dumps(seen)[:900], flush=True)
    if not holds:
        wrong.append(what)


def main() -> int:
    ask = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ask.add_argument("app")
    ask.add_argument("--device", default="felt-try")
    args = ask.parse_args()

    def phone(*words: str) -> dict:
        done = subprocess.run(["frostline", "--device", args.device, *words, "--json"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=200)
        try:
            return json.loads(done.stdout.strip().splitlines()[-1])
        except (IndexError, ValueError):
            return {"ok": False, "message": (done.stdout + done.stderr)[-400:]}

    try:
        up = phone("up", args.app, "--minutes", "10")
        check("the app is up", up.get("ok"), message=up.get("message"))
        phone("tap", "Success")
        first = phone("device", "haptics")
        check("the first", first.get("began") and first.get("felt") == [], got=first)
        for button in WANT:
            phone("tap", button)
        got = phone("device", "haptics")
        felt = got.get("felt") or []
        check("each button", [(x["kind"], x.get("style"), x.get("intensity")) for x in felt] == list(WANT.values()) and got.get("count") == len(WANT) and not got.get("began"), got=got)
        ago = [x["ago_ms"] for x in felt]
        check("the times", ago and ago == sorted(ago, reverse=True) and ago[-1] < 10_000, ago_ms=ago)
        status = phone("status")
        check("after it", status.get("state") == "ready", state=status.get("state"))
    finally:
        phone("down", "--wait", "--no-refill")
    print("RESULT", "right" if not wrong else "wrong: " + ", ".join(wrong))
    return bool(wrong)


if __name__ == "__main__":
    sys.exit(main())
