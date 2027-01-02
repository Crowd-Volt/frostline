#!/usr/bin/env python3
"""set_try.py SetTry.app [--device NAME]: does `tap LABEL --set VALUE` bring a control to its value? On a machine with Frostline.

The app (SetTry/, built with `flb build`) has two sliders, a switch, a stepper, a wheel picker and a date picker, and writes at its top what each has
told it. So every line is checked twice: by the value in Frostline's answer, and by the app's own words, which Frostline does not make. Then the same
with a switch of Apple's Settings, and with two sliders that write their numbers as a region does ("12,5 %", "1,000"). When the call's time
is up between two touches, the answer says that, and not that the control is gone. Exit 0 when all hold. It starts and ends the device NAME (set-try), and touches no other."""

import argparse
import json
import re
import subprocess
import sys
import tempfile
import time

# the label, the values, what the answer says, and what the app says then
ASKED = (
    ("Volume", ("80%",), ["80%"], r"volume 0\.(80|79[5-9])"),
    ("Volume", ("12%",), ["12%"], r"volume 0\.(12|11[5-9])"),
    ("Volume", ("13",), ["13%"], r"volume 0\.(13|12[5-9])"),
    ("Volume", ("100%",), ["100%"], r"volume 1\.000"),
    ("Volume", ("0%",), ["0%"], r"volume 0\.00"),
    ("Volume", ("50%",), ["50%"], r"volume 0\.(50|49[5-9])"),
    ("Stars", ("5",), ["5"], "stars 5"),
    ("Stars", ("1",), ["1"], "stars 1"),
    ("Wifi", ("on",), ["on"], "1 on"),
    ("Wifi", ("on",), ["on"], "1 on"),
    ("Wifi", ("off",), ["off"], "1 off"),
    ("Count", ("4",), ["4"], "4 off"),
    ("Count", ("0",), ["0"], "0 off"),
    ("Pear", ("Apple",), ["Apple"], "Apple M"),
    ("Apple", ("Quince",), ["Quince"], "Quince M"),
    ("8 o’clock", ("-", "9", "47", "PM"), ["Fri, Jan 15", "9 o’clock", "47 minutes", "PM"], "1/15/2027, 9:47"),
    ("9 o’clock", ("Feb 3", "11", "5", "AM"), ["Wed, Feb 3", "11 o’clock", "05 minutes", "AM"], "2/3/2027, 11:05"),
    ("11 o’clock", ("9",), ["Wed, Feb 3", "9 o’clock", "05 minutes", "AM"], "2/3/2027, 9:05"),
)
REFUSED = (
    ("Quince", ("Mango",), 'the wheel has no "Mango"'),
    ("Volume", ("loud",), "a slider takes a number or a percentage"),
    ("9 o’clock", ("9", "5"), "it has 4 wheels"),
    ("Count", ("25",), "it stays at 20"),
)
wrong = []


def check(what: str, holds: object, **seen: object) -> None:
    print(("right  " if holds else "WRONG  ") + what, json.dumps(seen, ensure_ascii=False)[:700], flush=True)
    if not holds:
        wrong.append(what)


def main() -> int:
    ask = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ask.add_argument("app")
    ask.add_argument("--device", default="set-try")
    args = ask.parse_args()

    def phone(*words: str) -> dict:
        done = subprocess.run(["frostline", "--device", args.device, *words, "--json"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=200)
        try:
            return json.loads(done.stdout.strip().splitlines()[-1])
        except (IndexError, ValueError):
            return {"ok": False, "message": (done.stdout + done.stderr)[-400:]}

    def said() -> str:
        return " | ".join(str(x.get("label")) for x in phone("look").get("labels") or [])[:400].replace("\u202f", " ")

    up = phone("up", args.app, "--minutes", "12")
    check("the app is up", up.get("ok"), message=up.get("message"))
    touches = seconds = 0
    for label, values, want, words in ASKED:
        flags = [f"--set={value}" for value in values]
        before = time.monotonic()
        got = phone("tap", label, *flags)
        took = time.monotonic() - before
        says = said()
        check(f"{label} to {' '.join(values)}", got.get("ok") and got.get("value") == want and re.search(words, says), touches=got.get("touches"), s=round(took, 1),
              value=got.get("value"), message=got.get("message"), app=None if re.search(words, says) else says)
        touches, seconds = touches + (got.get("touches") or 0), seconds + took
    print(f"{len(ASKED)} values, {touches} touches, {seconds:.1f} s")
    for label, values, words in REFUSED:
        got = phone("tap", label, *(f"--set={value}" for value in values))
        check(f"{label} to {' '.join(values)} is refused", got.get("ok") is False and words in str(got.get("message")), message=got.get("message"))
    with tempfile.NamedTemporaryFile("w", suffix=".ts") as script:
        script.write('const r = d.tap("Volume", {set: "30%"}); console.log(r.value, r.touches);')
        script.flush()
        done = subprocess.run(["frostline", "--device", args.device, "run", script.name], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=200)
    check("in a script", done.returncode == 0 and "30%" in done.stdout, out=(done.stdout + done.stderr)[-300:])
    for most in (1.5, 2.5, 3.5):  # twenty taps take longer
        phone("tap", "Count", "--set", "0")
        got = phone("tap", "Count", "--set", "20", "--deadline", str(most))
        check(f"a deadline of {most} s", got.get("ok") is False and "gone" not in str(got.get("message")) and re.search("time was up|deadline passed", str(got.get("message"))),
              error=got.get("error"), message=got.get("message"))
    phone("down", "--wait")

    # a slider without steps is brought to half a percent of what was asked
    for region, label, value, shows, words in (("de_DE", "Tempo", "12,5 %", r"1[23],\d\s%", r"tempo 1[23]\.\d"), ("en_US", "Distance", "1000", "1,000", r"distance 1000\.0"), ("en_US", "Distance", "1,500", "1,500", r"distance 1500\.0")):
        up = phone("up", args.app, "--minutes", "5", "--locale", region, "--app-arg", "numbers")
        got = phone("tap", label, "--set", value)
        says = said()
        check(f"{label} to {value} in {region}", got.get("ok") and re.fullmatch(shows, (got.get("value") or [""])[0]) and re.search(words, says), touches=got.get("touches"), value=got.get("value"),
              was=got.get("was"), message=got.get("message") or up.get("message"), app=says)
        phone("down", "--wait")

    up = phone("up", "settings", "--minutes", "5")
    steps = [phone("tap", label, "--scroll", "3") for label in ("Accessibility", "Motion")]
    for value in ("on", "off"):
        got = phone("tap", "Reduce Motion", "--set", value)
        check(f"Settings: Reduce Motion {value}", got.get("ok") and got.get("value") == [value], touches=got.get("touches"), message=got.get("message"),
              before=[step.get("message") for step in steps])
    phone("down", "--wait")
    print("RESULT " + ("WRONG: " + ", ".join(wrong) if wrong else "right"))
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
