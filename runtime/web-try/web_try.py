#!/usr/bin/env python3
"""web_try.py WebTry.app [--device NAME]: does `device web` see into the web views of an app? On a machine with Frostline.

The app (WebTry/, built with `flb build`) shows a shop's page that allows no script but its own, a small page below it, and a hidden one. Checked, each
with a line:
  the list     the two pages that are on the screen, the large one first, and not the hidden one
  values       a text, the page's own variable, an element, an object that holds itself, a promise, statements with a return
  a secret     what stands in a password field is in no answer
  failures     a script that throws, one that cannot be read, a page that there is not, a promise that never ends
  the console  from the first question on: what the page logs, a rejected promise and an error, after a real tap on its button
  a reload     the console of the page that is loaded again has its first line
  after it     the app is ready
Exit 0 when all hold. It starts and ends the device NAME (web-try), and touches no other."""

import argparse
import json
import subprocess
import sys
import time

wrong = []


def check(what: str, holds: object, **seen: object) -> None:
    print(("right  " if holds else "WRONG  ") + what, json.dumps(seen)[:900], flush=True)
    if not holds:
        wrong.append(what)


def main() -> int:
    ask = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ask.add_argument("app")
    ask.add_argument("--device", default="web-try")
    args = ask.parse_args()

    def phone(*words: str) -> dict:
        began = time.monotonic()
        done = subprocess.run(["frostline", "--device", args.device, *words, "--json"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=200)
        try:
            return json.loads(done.stdout.strip().splitlines()[-1]) | {"took": round(time.monotonic() - began, 3)}
        except (IndexError, ValueError):
            return {"ok": False, "message": (done.stdout + done.stderr)[-400:]}

    def value(script: str, *words: str) -> object:
        got = phone("device", "web", script, "--page", shop, *words)
        return got.get("value") if got.get("ok") else got

    try:
        up = phone("up", args.app, "--minutes", "10")
        check("the app is up", up.get("ok"), message=up.get("message"))
        pages = []
        for _ in range(40):
            pages = phone("device", "web").get("pages") or []
            if sorted(p["title"] for p in pages) == ["Help", "Shop"]:
                break
            time.sleep(0.5)
        shop = str(next((p["page"] for p in pages if p["title"] == "Shop"), 1))
        check("the list", len(pages) == 2 and pages[0]["title"] == "Shop" and all(p["url"] == "https://shop.example/" and p["at"][2] > 300 for p in pages), pages=pages)
        check("a text", value("document.title") == "Shop", got=value("document.title"))
        check("the page's variable", value("cart") == {"items": ["tea", "milk"], "total": 7.5}, got=value("cart"))
        check("an element", value("document.querySelector('li')") == "<li>tea</li>", got=value("document.querySelector('li')"))
        check("holds itself", value("ring") == {"me": "(it holds itself)"}, got=value("ring"))
        check("a promise", value("new Promise(done => setTimeout(() => done(42), 300))") == 42)
        check("statements", value("const n = document.querySelectorAll('li').length;\nreturn n * 2 // twice") == 4)
        secret = [value("document.getElementById('secret').value"), value("document.body.innerHTML"), value("[...document.querySelectorAll('input')].map(e => e.value)")]
        check("a secret", "horse" not in json.dumps(secret) and "Robin" in json.dumps(secret), got=secret)
        got = value("nowhere.at")
        check("throws", got["error"] == "script-failed" and "nowhere" in got["message"], got=got)
        got = value("return (")
        check("cannot be read", got["error"] == "script-failed", got=got)
        got = phone("device", "web", "1", "--page", "3")
        check("no such page", got.get("error") == "not-found", got=got)
        got = value("new Promise(() => 0)", "--timeout", "1")
        check("never ends", got["error"] == "timeout", got=got)
        first = phone("device", "web", "--console", "--page", shop)
        check("the console begins", first.get("began") and first.get("lines") == [], got=first)
        phone("tap", "Buy")
        time.sleep(1)
        then = phone("device", "web", "--console", "--page", shop)
        lines = [(x["level"], x["text"]) for x in then.get("lines") or []]
        check("the console", ("warn", "bought 3") in lines and any("no money" in t for _, t in lines) and any("missing" in t for _, t in lines), got=then)
        phone("tap", "Load again")
        time.sleep(2)
        again = phone("device", "web", "--console", "--page", shop)
        check("a reload", any(x["text"].startswith("loaded") for x in again.get("lines") or []), got=again)
        took = sorted(phone("device", "web", "1+1", "--page", shop)["took"] for _ in range(20))
        status = phone("status")
        check("after it", status.get("state") == "ready", state=status.get("state"), call_s={"middle": took[10], "slowest": took[-1]})
    finally:
        phone("down", "--wait", "--no-refill")
    print("RESULT", "right" if not wrong else "wrong: " + ", ".join(wrong))
    return bool(wrong)


if __name__ == "__main__":
    sys.exit(main())
