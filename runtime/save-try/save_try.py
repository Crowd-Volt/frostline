#!/usr/bin/env python3
"""save_try.py SaveTry.app [--device NAME]: does `test save` write down what was done, and does that run? On a machine with Frostline.

It uses the app (SaveTry/, built with `flb build`) once by hand, saves that, and hands the file to `test flow`. Checked, each with a line and a word:
  by hand        every call of the walk worked
  saved          the steps and checks are as many as the calls that act and look; PASSWORD is asked for
  no secret      the password is nowhere in the file, neither the one given with --secret nor the one that was only typed into its field
  it runs        `test flow` passes on the same phone, every step
  it notices     the same flow with one text changed fails at that step
  after down     the run can be saved when its phone is gone
Exit 0 when all hold. It starts and ends the device NAME (save-try), and touches no other."""

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

WALK = (
    ("look",),
    ("tap", "Load"),
    ("tap", "--index", "1", "Remove"),
    ("expect", "--visible", "second"),
    ("wait", "Costs $5 (today)"),
    ("tap", "name"),
    ("type", "Ada ${HOME}"),
    ("type", "--secret", "--into", "Password"),
    ("expect", "--visible", "6 characters for Ada ${HOME}"),
    ("key", "dismiss"),
    ("tap", "Ask", "--expect-visible", "Delete the cart?"),
    ("look",),
    ("tap", "Cancel"),
    ("device", "appearance", "dark"),
    ("expect", "--visible", "kept"),
)
SECRET, CHECKS = "geheim", 5
wrong = []


def frostline(device: str, *words: str, text: str | None = None) -> dict:
    done = subprocess.run(["frostline", "--device", device, *words, "--json"], input=text or "", capture_output=True, text=True, timeout=200)
    try:
        return json.loads(done.stdout.strip().splitlines()[-1])
    except (IndexError, ValueError):
        return {"ok": False, "message": (done.stdout + done.stderr)[-400:]}


def check(what: str, holds: object, **seen: object) -> None:
    print(("right  " if holds else "WRONG  ") + what, json.dumps(seen)[:900], flush=True)
    if not holds:
        wrong.append(what)


def main() -> int:
    ask = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ask.add_argument("app")
    ask.add_argument("--device", default="save-try")
    a = ask.parse_args()
    device = a.device
    with tempfile.TemporaryDirectory() as folder:
        file = Path(folder, "saved.yaml")
        up = frostline(device, "up", a.app, "--minutes", "10")
        if not up.get("ok"):
            check("the app starts", False, answer=up)
            return 1
        try:
            failed = []
            for words in WALK:
                said = frostline(device, *words, text=SECRET + "\n" if "--secret" in words else None)
                if not said.get("ok"):
                    failed.append([words, said.get("message")])
            check("by hand", not failed, failed=failed)
            saved = frostline(device, "test", "save", str(file))
            text = file.read_text() if file.exists() else ""
            print(text)
            check("saved", saved.get("ok") and saved.get("checks") == CHECKS and saved.get("needs") == ["PASSWORD"], answer=saved)
            check("no secret", text and SECRET not in text)
            env = Path(folder, "env")
            env.write_text(f"PASSWORD={SECRET}\n")
            env.chmod(0o600)
            ran = frostline(device, "test", "flow", str(file), "--env-file", str(env))
            check("it runs", ran.get("ok") and ran.get("passed") == saved.get("steps"), passed=ran.get("passed"), failed=ran.get("failed"), message=ran.get("message"))
            other = Path(folder, "other.yaml")
            other.write_text(text.replace('assertVisible: "second"', 'assertVisible: "third"'))
            ran = frostline(device, "test", "flow", str(other), "--env-file", str(env))
            check("it notices", not ran.get("ok") and ran.get("failed") == 1, passed=ran.get("passed"), message=ran.get("message"))
        finally:
            frostline(device, "down", "--wait")
        again = frostline(device, "test", "save", "--all")
        check("after down", again.get("ok") and "launchApp" in str(again.get("flow")) and SECRET not in str(again.get("flow")), steps=again.get("steps"))
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
