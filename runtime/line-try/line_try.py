"""Tries `frostline device at FILE:LINE` on LineTry: what the variables hold in a loop, in an async function, in a closure and in a generic function,
who called, and that the app goes on as if nothing had been there: not when the line holds a lock that the value's own `description` takes, not when a
value is half changed, not when four threads come by at once. A crash after a look is told as that crash.

  flb build runtime/line-try/LineTry --config Debug
  python3 runtime/line-try/line_try.py PATH/TO/LineTry.app --device NAME

The object files of the build must still be where the build left them. With --stale OBJECT, the object file of a build whose work() differs, it is put in
their place for a moment: that build is refused."""

import argparse
import json
import os
import pty
import re
import subprocess
import sys
import time
from pathlib import Path

SOURCE = Path(__file__).with_name("App.swift")
SOURCE = (
    SOURCE if SOURCE.exists() else SOURCE.parent / "LineTry/App.swift"
).read_text()
wrong = []


def object_of(app: str) -> str:
    """The object file that the program names: the linker writes its path into the symbol table."""
    found = re.search(rb"/[^\0]*/App[^/\0]*\.o\0", Path(app, "LineTry").read_bytes())
    return found[0][:-1].decode() if found else ""


def check(what: str, holds: object, **seen: object) -> None:
    print(
        ("right  " if holds else "WRONG  ") + what, json.dumps(seen)[:1500], flush=True
    )
    if not holds:
        wrong.append(what)


def main() -> int:
    ask = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ask.add_argument("app")
    ask.add_argument("--device", default="line-try")
    ask.add_argument("--stale")
    args = ask.parse_args()

    def phone(*words: str) -> dict:
        began = time.monotonic()
        done = subprocess.run(
            ["frostline", "--device", args.device, *words, "--json"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=200,
        )
        try:
            got = json.loads(done.stdout.strip().splitlines()[-1])
        except (IndexError, ValueError):
            got = {"ok": False, "message": (done.stdout + done.stderr)[-400:]}
        return got | {"took": round(time.monotonic() - began, 3)}

    def at(line: int, *words: str) -> dict:
        return phone("device", "at", f"App.swift:{line}", *words)

    def held(hit: dict) -> dict[str, str]:
        return {v["name"]: v.get("value", "?") for v in hit["vars"]}

    def line(words: str) -> int:
        return next(n for n, text in enumerate(SOURCE.splitlines(), 1) if words in text)

    def said(word: str) -> str:
        labels = [str(x.get("label")) for x in phone("look").get("labels") or []]
        return next((x for x in labels if x.startswith(word)), "")

    def until(words: str) -> bool:
        end = time.monotonic() + 15
        while time.monotonic() < end:
            if said(words) == words:
                return True
            time.sleep(0.3)
        return False

    def items() -> int:
        found = re.search(
            r"(\d+) items", json.dumps(phone("look").get("text") or phone("look"))
        )
        return int(found[1]) if found else -1

    try:
        up = phone("up", args.app, "--minutes", "15")
        check("the app is up", up.get("ok"), message=up.get("message"))
        before = items()
        got = at(11, "--tap", "Add")
        one = held(got["hits"][0]) if got.get("ok") else {}
        check(
            "in a loop",
            one.get("n") == "0"
            and one.get("price") == "1.25"
            and one.get("sum", "").startswith("0")
            and one.get("times") == "3"
            and '"milk"' in one.get("item", "")
            and "items: 1 element" in one.get("self", "")
            and got["took"] < 8,
            got=got,
        )
        check(
            "who called",
            got.get("ok")
            and got["hits"][0]["in"].startswith("LineTry.Cart.add")
            and [
                c
                for c in got["hits"][0]["callers"]
                if c.get("line") == line('Button("Add")')
            ],
            callers=got.get("hits", [{}])[0].get("callers"),
        )
        check("the app went on", items() == before + 3, before=before, now=items())
        got = at(11, "--tap", "Add", "--times", "3")
        check(
            "three turns",
            got.get("ok")
            and [held(h).get("n") for h in got["hits"]] == ["0", "1", "2"]
            and [held(h).get("sum", "")[:4] for h in got["hits"]]
            == ["0", "1.25", "3.75"],
            took=got.get("took"),
            hits=[held(h) for h in got.get("hits", [])],
        )
        got = at(line("func add(_ item"), "--tap", "Add")
        check(
            "the line of the function itself",
            got.get("ok") and {"item", "times", "self"} == set(held(got["hits"][0])),
            vars=held((got.get("hits") or [{"vars": []}])[0]),
        )
        got = at(line("let twice = length"), "--tap", "Later")
        check(
            "a closure and an async function",
            got.get("ok")
            and held(got["hits"][0]).get("name") == '"bread"'
            and held(got["hits"][0]).get("length") == "5",
            got=got,
        )
        got = at(line("return said +"), "--tap", "Generic")
        check(
            "a generic function",
            got.get("ok")
            and held(got["hits"][0]).get("value") == "5"
            and "x: 7" in held(got["hits"][0]).get("hidden", ""),
            got=got,
        )
        got = at(line("    n += 1"), "--tap", "Locked")
        check(
            "a value that is locked, and whose description takes the lock",
            got.get("ok")
            and "n: 0" in held(got["hits"][0]).get("self", "")
            and until("locked 1"),
            got=got,
        )
        got = at(line("  c += 1"), "--tap", "Inout")
        check(
            "a value that is half changed",
            got.get("ok")
            and held(got["hits"][0]).get("c") == "0"
            and "n: 7" in held(got["hits"][0]).get("o", "")
            and until("inout 1"),
            got=got,
        )
        got = at(line("  let sum = twice"), "--tap", "Threads", "--times", "20")
        passes = [(held(h).get("id"), held(h).get("n")) for h in got.get("hits", [])]
        check(
            "four threads, each pass once",
            len(passes) == 20 == len(set(passes))
            and all(held(h)["twice"] == str(2 * int(held(h)["n"])) for h in got["hits"])
            and until("threads 642400"),
            passes=passes,
            sum=said("threads"),
        )
        if args.stale:
            file = Path(object_of(args.app))
            kept = file.read_bytes()
            try:
                file.write_bytes(Path(args.stale).read_bytes())
                got = at(line("  let sum = twice") + 1)
            finally:
                file.write_bytes(kept)
            check(
                "another build is refused",
                got.get("error") == "not-found"
                and "is not this build" in str(got.get("message")),
                got=got,
            )
        before = items()
        got = at(11, "--timeout", "2")
        check(
            "nobody comes by",
            got.get("error") == "timeout" and got["took"] < 8,
            got=got,
        )
        tapped = phone("tap", "Add")
        check(
            "and nothing stays there",
            tapped.get("ok") and items() == before + 3,
            now=items(),
        )
        check("no such control", at(11, "--tap", "Nobody").get("error") == "not-found")
        check("a line without code", "no code" in str(at(900).get("message")))
        got = phone("device", "at", "Other.swift:3")
        check(
            "another file",
            got.get("error") == "not-found"
            and "was not built from" in str(got.get("message")),
            got=got,
        )
        ours, theirs = pty.openpty()  # words come in a terminal, JSON in a pipe
        subprocess.run(
            [
                "frostline",
                "--device",
                args.device,
                "device",
                "at",
                "App.swift:11",
                "--tap",
                "Add",
            ],
            stdin=subprocess.DEVNULL,
            stdout=theirs,
            stderr=subprocess.DEVNULL,
            timeout=100,
        )
        os.close(theirs)
        words = b""
        try:
            while part := os.read(ours, 65536):
                words += part
        except OSError:
            pass  # Linux ends a terminal's other side with an error
        words = words.decode(errors="replace").replace("\r\n", "\n")
        print(words)
        check(
            "in words",
            words.startswith("App.swift:11 in LineTry.Cart.add")
            and "\n  n = 0\n" in words,
        )
        check("the app lives", phone("status").get("state") == "ready")
        phone("tap", "Fall")
        time.sleep(2)
        got = phone("autopsy")
        verdict = got.get("verdict") or {}
        check(
            "a crash after all this is told as itself",
            (verdict.get("signal") or {}).get("name") == "SIGSEGV"
            and verdict.get("fault_address") == "0x48",  # what fall(1) reads
            verdict=verdict,
        )
    finally:
        phone("down")
    print("RESULT", "wrong: " + ", ".join(wrong) if wrong else "right")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
