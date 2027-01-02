#!/usr/bin/env python3
"""near_try.py NearTry.app [--device NAME]: does an app find the services around it? On a machine with Frostline.

The app (NearTry/, built with `flb build`) uses Apple's Network framework. Checked, each with a line and a word:
  own         it finds the service that it offers itself: so Expo Go for SDK 55 and others ask whether the local network is allowed, and wait without an end
  another     a browser alone finds a service that somebody else offers
  gone        and hears when that one is taken back
  nobody      a browser whose service nobody offers is ready and finds nothing: as in Apple's Simulator, which has no local network privacy
Told but not counted, because it does not hold yet: "connected", whether bytes come through a connection to the service it found.
It also says how many of the machine's network interfaces have an IPv6 address alone (the host's end of a container's veth): with none the trial is right
also without the change that left them out. Exit 0 when all hold. It starts and ends the device NAME (near-try), and touches no other."""

import argparse
import json
import subprocess
import sys
import time

WANT = {"own": "found", "another": "found", "gone": "heard", "nobody": "ready"}


def main() -> int:
    ask = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ask.add_argument("app")
    ask.add_argument("--device", default="near-try")
    args = ask.parse_args()

    def phone(*words: str) -> dict:
        done = subprocess.run(["frostline", "--device", args.device, *words, "--json"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=200)
        try:
            return json.loads(done.stdout.strip().splitlines()[-1])
        except (IndexError, ValueError):
            return {"ok": False, "message": (done.stdout + done.stderr)[-400:]}

    cards = json.loads(subprocess.run(["ip", "-j", "addr"], capture_output=True, text=True, check=True).stdout)
    kinds = [{a["family"] for a in card["addr_info"]} for card in cards if "UP" in card["flags"]]
    print("interfaces", len(kinds), "of them with IPv6 alone", kinds.count({"inet6"}), flush=True)
    said: dict[str, str] = {}
    try:
        up = phone("up", args.app, "--minutes", "10")
        print("right  the app is up" if up.get("ok") else "WRONG  the app is up " + str(up.get("message")), flush=True)
        end = time.monotonic() + 20
        while up.get("ok") and time.monotonic() < end and said != WANT | {"connected": "hello"}:
            labels = [x.get("label", "") for x in phone("look").get("labels") or []]
            said = dict(x.split(": ", 1) for x in labels if x.split(": ", 1)[0] in (*WANT, "connected"))
            time.sleep(1)
    finally:
        phone("down", "--wait", "--no-refill")
    wrong = [what for what, want in WANT.items() if said.get(what) != want]
    for what, want in WANT.items():
        print("WRONG " if what in wrong else "right ", what, json.dumps({"want": want, "said": said.get(what)}), flush=True)
    print("open   connected", json.dumps({"want": "hello", "said": said.get("connected")}))
    print("RESULT", "right" if not wrong else "wrong: " + ", ".join(wrong))
    return bool(wrong)


if __name__ == "__main__":
    sys.exit(main())
