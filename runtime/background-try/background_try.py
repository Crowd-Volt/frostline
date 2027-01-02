#!/usr/bin/env python3
"""background_try.py BackgroundTry.app [--device NAME]: does `device background-task` run an app's background tasks? On a machine with Frostline.

The app (BackgroundTry/, built with `flb build`) registers five tasks and writes on its screen what each handler got and did. Checked, each with a line:
  as Apple's   submitting a request is refused with code 1, as in Apple's simulator
  the list     the five identifiers, and not one of them ran by itself
  refresh      an app refresh that takes half a second: done with success, and the handler got a BGAppRefreshTask
  clean        a processing task that is done without success: no error, and the command exits with 0
  the kind     the app has both background modes, so a call without --kind is asked for it
  slow         it works until it hears that its time is over, and stops then
  stuck        the two mistakes: a handler that never says that it is done, and one that does not listen when its time is over
  ends         a task in which the app ends: an error that says so, and after a relaunch the next task runs
  at home      the same refresh with the app in the background
  after it     the app is ready and its last task is on its screen
Exit 0 when all hold. It starts and ends the device NAME (background-try), and touches no other."""

import argparse
import json
import subprocess
import sys

APP = "dev.frostline.BackgroundTry."
wrong = []


def check(what: str, holds: object, **seen: object) -> None:
    print(("right  " if holds else "WRONG  ") + what, json.dumps(seen)[:700], flush=True)
    if not holds:
        wrong.append(what)


def main() -> int:
    ask = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ask.add_argument("app")
    ask.add_argument("--device", default="background-try")
    args = ask.parse_args()

    def phone(*words: str) -> dict:
        done = subprocess.run(["frostline", "--device", args.device, *words, "--json"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=200)
        try:
            return json.loads(done.stdout.strip().splitlines()[-1])
        except (IndexError, ValueError):
            return {"ok": False, "message": (done.stdout + done.stderr)[-400:]}

    def task(name: str, *words: str) -> dict:
        got = phone("device", "background-task", APP + name, *words)
        return {k: got.get(k) for k in ("ok", "kind", "success", "expired", "took_ms", "error", "message") if k in got}

    def said() -> dict[str, str]:
        return dict(x["label"].split(": ", 1) for x in phone("look").get("labels") or [] if ": " in x.get("label", ""))

    try:
        up = phone("up", args.app, "--minutes", "10")
        check("the app is up", up.get("ok"), message=up.get("message"))
        first = said()
        check("as Apple's", first.get("submit") == "refused with 1", said=first)
        listed = phone("device", "background-task")
        names = [x["task"].removeprefix(APP) for x in listed.get("tasks") or []]
        check("the list", names == ["clean", "ends", "refresh", "slow", "stuck"] and not any("running" in x for x in listed["tasks"]), names=names, message=listed.get("message"))
        got, now = task("refresh", "--kind", "refresh"), said()
        check("refresh", got.get("success") and 400 < got["took_ms"] < 5000 and now.get("refresh") == "ran as BGAppRefreshTask", got=got, said=now.get("refresh"))
        got, now = task("clean", "--kind", "processing"), said()
        code = subprocess.run(["frostline", "--device", args.device, "device", "background-task", APP + "clean", "--kind", "processing"], stdin=subprocess.DEVNULL, capture_output=True, timeout=200).returncode
        check("clean", got.get("ok") and got.get("success") is False and now.get("clean") == "ran as BGProcessingTask" and code == 0, got=got, said=now.get("clean"), code=code)
        got = task("slow")
        check("the kind", got.get("error") == "usage" and said().get("slow") == "-", got=got)
        got, now = task("slow", "--kind", "processing", "--expire-after", "1"), said()
        check("slow", got.get("expired") and got.get("success") is False and now.get("slow") == "stopped in time", got=got, said=now.get("slow"))
        got = task("stuck", "--kind", "refresh", "--timeout", "3")
        check("stuck: never done", got.get("error") == "timeout", got=got)
        phone("relaunch")
        got = task("stuck", "--kind", "refresh", "--expire-after", "1")
        check("stuck: does not listen", got.get("error") == "no-expiration-handler", got=got)
        phone("relaunch")
        got = task("ends", "--kind", "refresh")
        check("ends", got.get("ok") is False and got.get("error") not in (None, "timeout"), got=got)
        again = phone("relaunch")
        got = task("refresh", "--kind", "refresh")
        check("ends, and the next one", got.get("success"), got=got, relaunch=again.get("message"))
        phone("device", "home")
        got = task("refresh", "--kind", "refresh")
        check("at home", got.get("success"), got=got)
        phone("device", "foreground")
        status = phone("status")
        check("after it", status.get("state") == "ready" and said().get("refresh") == "ran as BGAppRefreshTask", state=status.get("state"))
    finally:
        phone("down", "--wait", "--no-refill")
    print("RESULT", "right" if not wrong else "wrong: " + ", ".join(wrong))
    return bool(wrong)


if __name__ == "__main__":
    sys.exit(main())
