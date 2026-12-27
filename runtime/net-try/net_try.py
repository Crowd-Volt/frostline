#!/usr/bin/env python3
"""net_try.py NetTry.app [--device NAME] [--timeout S]: do `net calls`, `net fake` and `net clear` tell the truth? On a machine with Frostline.

The app (NetTry/) knows nothing of Frostline and asks a server in 18 ways. The server is ours (server.py, port 17490, and 17491 for the connection
that no recorder sees) and keeps its own list. Checked, each with a line and a word:
  the record     every call as the server heard it: method, address, status, both sizes, and the bytes of the short bodies
  one fake       its bytes, status and headers in all 18 ways, and the server hears nothing
  failures       offline, timeout and lost with the codes an iPhone gives
  taken back     the server's own bytes again: nothing of a fake stays in a cache
  not seen       a socket of the app's own, a web socket, a background session and a web view are said
Exit 0 when all hold. It starts and ends the device NAME (net-try), and touches no other."""

import argparse
import collections
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import server

PORT = 17490
WAYS = 18
MARK = {"offline": "-1009", "timeout": "-1001", "lost": "-1005"}


class Phone:
    def __init__(self, device: str, timeout: float) -> None:
        self.device, self.timeout = device, timeout

    def __call__(self, *words: str, ok: bool = True) -> dict:
        done = subprocess.run(["frostline", "--device", self.device, *words, "--json"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=self.timeout + 60)
        reply = json.loads(done.stdout.strip().splitlines()[-1])
        if ok and not reply.get("ok"):
            sys.exit(f"frostline {' '.join(words)}: {reply.get('message') or reply}")
        return reply

    def run_all(self) -> dict[str, str]:
        """a tap on Run all; what the app then says of each way"""
        self("tap", "Run all")
        self("wait", f"done {WAYS}", "--timeout", f"{self.timeout:g}")
        lines = [row["label"].partition(": ") for row in self("look", "--labels", "200")["labels"]]
        return {name: said for name, colon, said in lines if colon}


class Check:
    def __init__(self) -> None:
        self.wrong = 0

    def __call__(self, holds: bool, *say: object) -> None:
        self.wrong += not holds
        print("ok   " if holds else "WRONG", *say, flush=True)


def compared(phone: Phone, heard: list[dict], check: Check) -> None:
    """the phone's list against the server's, address by address"""
    here, there = collections.defaultdict(list), collections.defaultdict(list)
    for call in phone("net", "calls", "--last", str(len(heard) + 5))["calls"]:
        url = urlsplit(call["url"])
        here[call["method"], url.path + ("?" + url.query if url.query else "")].append(call)
    for row in heard:
        there[row["method"], row["path"]].append(row)
    for key in sorted(there):
        mine, wrong = [c for c in here[key] if not c.get("cache")], []
        if len(mine) != len(there[key]):
            wrong.append(f"{len(mine)} calls, the server heard {len(there[key])}")
        for call, row in zip(mine, there[key], strict=False):
            full = phone("net", "calls", call["id"], "--show", "body")["call"]
            pairs = [("status", call.get("status"), row["status"]), ("size", call["size"], row["size"])]
            if "body_note" not in full:
                pairs.append(("body", server.checksum(full.get("body", "").encode()), row["sum"]))
            if "sent_note" not in full:
                pairs.append(("sent", server.checksum(full.get("sent", "").encode()), row["sent_sum"]))
            wrong += [f"{what}: {one}, the server says {two}" for what, one, two in pairs if one != two]
        check(not wrong, "record:", *key, "; ".join(wrong))


def tried(phone: Phone, app: str, heard: list[dict], check: Check) -> None:
    phone("up", app)
    first = phone("net", "calls")
    check(first["total"] == 0, "nobody asked before:", first["record"])
    own = phone.run_all()
    check(len(own) == WAYS and all("error" not in said for said in own.values()), "the server's own answers:", len(own), "ways")
    compared(phone, list(heard), check)

    body = os.urandom(30000)
    heard.clear()
    with tempfile.NamedTemporaryFile() as file:
        file.write(body)
        file.flush()
        phone("net", "fake", "--status", "203", "--file", file.name, "--header", "X-Try: from the fake", "--header", "Content-Type: application/x-try", "--header", "Cache-Control: max-age=600")
    want = f"{len(body)} {server.checksum(body)}"
    for name, said in phone.run_all().items():
        whole = "- " + want if name == "contents-of" else f"203 {want} from the fake application/x-try"
        holds = said.startswith("203 ") and " from the fake application/x-try" in said if name == "lines" else said.startswith(whole)  # lines are the app's own cut of the bytes
        check(holds, "one fake:", name, "" if holds else said)
    check(not heard, "one fake: the server heard of", len(heard), "calls")
    phone("net", "clear")

    for word, code in MARK.items():
        phone("net", "fake", "--fail", word)
        said = phone.run_all()
        off = {name: text for name, text in said.items() if f"NSURLErrorDomain {code} " not in text and name not in ("contents-of", "cached-only")}
        check(not off and "error" in said["contents-of"], f"--fail {word}: {code} in every way", off or "")
        phone("net", "clear")

    heard.clear()
    again = phone.run_all()
    check(again == own, "taken back: the server's own answers", {k: v for k, v in again.items() if v != own.get(k)} or "")
    phone("net", "fake", "/nobody-asks-this", "--status", "500")
    check(any("no call met fake" in line for line in phone("net", "calls").get("unmet", [])), "a fake that nobody met is said")
    phone("net", "clear")

    phone("tap", "Besides")
    phone("wait", "besides", "--timeout", "20")
    unseen = " ".join(phone("net", "calls").get("not_seen", []))
    for word in ("web socket", "background session", "web view", f"127.0.0.1 {PORT + 1}"):
        check(word in unseen, "not seen, and said:", word)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("app")
    parser.add_argument("--device", default="net-try")
    parser.add_argument("--timeout", type=float, default=60)
    args = parser.parse_args()
    phone, check, started = Phone(args.device, args.timeout), Check(), time.monotonic()
    heard = server.Handler.rows = []
    for port in (PORT, PORT + 1):
        threading.Thread(target=server.Server(("127.0.0.1", port), server.Handler).serve_forever, daemon=True).start()
    phone("down", "--wait", ok=False)
    try:
        tried(phone, str(Path(args.app).resolve()), heard, check)
    finally:
        phone("down", "--wait", ok=False)
    print(f"{check.wrong} wrong, {time.monotonic() - started:.0f} s")
    return int(check.wrong != 0)


if __name__ == "__main__":
    sys.exit(main())
