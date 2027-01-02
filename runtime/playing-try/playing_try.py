"""Tries `frostline device now-playing` on PlayTry: what the app tells the lock screen, and each button as its handler gets it.

flb build runtime/playing-try/PlayTry --config Release
python3 runtime/playing-try/playing_try.py PATH/TO/PlayTry.app --device NAME"""

import argparse
import json
import subprocess
import sys

wrong = []


def check(what: str, holds: object, **seen: object) -> None:
    print(
        ("right  " if holds else "WRONG  ") + what, json.dumps(seen)[:900], flush=True
    )
    if not holds:
        wrong.append(what)


def main() -> int:
    ask = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ask.add_argument("app")
    ask.add_argument("--device", default="playing-try")
    args = ask.parse_args()

    def phone(*words: str) -> dict:
        done = subprocess.run(
            ["frostline", "--device", args.device, *words, "--json"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=200,
        )
        try:
            return json.loads(done.stdout.strip().splitlines()[-1])
        except (IndexError, ValueError):
            return {"ok": False, "message": (done.stdout + done.stderr)[-400:]}

    def press(*words: str) -> tuple[dict, str]:
        return phone("device", "now-playing", *words), json.dumps(
            phone("look").get("labels", "")
        )

    try:
        up = phone("up", args.app, "--minutes", "10")
        check("the app is up", up.get("ok"), message=up.get("message"))
        got = phone("device", "now-playing")
        names = {b["button"]: b["enabled"] for b in got.get("buttons", [])}
        check(
            "before it plays",
            got.get("ok")
            and "playing" not in got
            and names
            == dict.fromkeys(("play", "pause", "next", "seek", "forward"), True),
            got=got,
        )
        phone("tap", "Start")
        got = phone("device", "now-playing").get("playing", {})
        check(
            "what it plays",
            got.get("title") == "Morning"
            and got.get("artist") == "The Clocks"
            and got.get("duration") == 180
            and got.get("rate") == 1,
            got=got,
        )
        for words, said, seen in (
            (("next",), "success", "plays Noon"),
            (("next",), "success", "plays Evening"),
            (("next",), "no-such-content", "said no next"),
            (("seek", "--to", "42.5"), "success", "said to 42.5"),
            (("forward",), "success", "said skip 15.0"),
            (("forward", "--to", "30"), "success", "said skip 30.0"),
            (("pause",), "success", "silent"),
            (("play",), "success", "plays Evening"),
        ):
            got, screen = press(*words)
            check(" ".join(words), got.get("said") == said and seen in screen, got=got)
        check("no handler", press("like")[0].get("error") == "not-found")
        check("the app lives", phone("status").get("state") == "ready")
    finally:
        phone("down")
    print("RESULT", "wrong: " + ", ".join(wrong) if wrong else "right")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
