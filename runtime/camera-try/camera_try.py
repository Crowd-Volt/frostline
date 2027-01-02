#!/usr/bin/env python3
"""camera_try.py CameraTry.app [--device NAME]: does an app's camera show the video that `device camera set --image` was given? On a machine
with Frostline.

The app (CameraTry/, built with `flb build`) opens the camera as any app does and writes which colours the frames had, in their order, and how
long each stayed. The first video is red, green, blue and white for half a second each, so its order, its speed and its second round show; the
second was filmed with the phone turned, so only a camera that heeds the track's turn shows red over blue. Then a picture, a file that is no
video, and no camera. Exit 0 when all hold. It starts and ends the device NAME (camera-try), and touches no other."""

import argparse
import base64
import json
import re
import struct
import subprocess
import sys
import tempfile
import time
import zlib
from pathlib import Path

# made with ffmpeg: 160 x 120, 10 frames a second, H.264
COLOURS = """
AAAAIGZ0eXBpc29tAAACAGlzb21pc28yYXZjMW1wNDEAAAAIZnJlZQAABF5tZGF0AAACrgYF//+q3EXpvebZSLeWLNgg2SPu73gyNjQgLSBjb3JlIDE2NCBy
MzEwOCAzMWUxOWY5IC0gSC4yNjQvTVBFRy00IEFWQyBjb2RlYyAtIENvcHlsZWZ0IDIwMDMtMjAyMyAtIGh0dHA6Ly93d3cudmlkZW9sYW4ub3JnL3gyNjQu
aHRtbCAtIG9wdGlvbnM6IGNhYmFjPTEgcmVmPTMgZGVibG9jaz0xOjA6MCBhbmFseXNlPTB4MzoweDExMyBtZT1oZXggc3VibWU9NyBwc3k9MSBwc3lfcmQ9
MS4wMDowLjAwIG1peGVkX3JlZj0xIG1lX3JhbmdlPTE2IGNocm9tYV9tZT0xIHRyZWxsaXM9MSA4eDhkY3Q9MSBjcW09MCBkZWFkem9uZT0yMSwxMSBmYXN0
X3Bza2lwPTEgY2hyb21hX3FwX29mZnNldD0tMiB0aHJlYWRzPTEgbG9va2FoZWFkX3RocmVhZHM9MSBzbGljZWRfdGhyZWFkcz0wIG5yPTAgZGVjaW1hdGU9
MSBpbnRlcmxhY2VkPTAgYmx1cmF5X2NvbXBhdD0wIGNvbnN0cmFpbmVkX2ludHJhPTAgYmZyYW1lcz0zIGJfcHlyYW1pZD0yIGJfYWRhcHQ9MSBiX2JpYXM9
MCBkaXJlY3Q9MSB3ZWlnaHRiPTEgb3Blbl9nb3A9MCB3ZWlnaHRwPTIga2V5aW50PTI1MCBrZXlpbnRfbWluPTEwIHNjZW5lY3V0PTQwIGludHJhX3JlZnJl
c2g9MCByY19sb29rYWhlYWQ9NDAgcmM9Y3JmIG1idHJlZT0xIGNyZj0zMC4wIHFjb21wPTAuNjAgcXBtaW49MCBxcG1heD02OSBxcHN0ZXA9NCBpcF9yYXRp
bz0xLjQwIGFxPTE6MS4wMACAAAAANGWIhAAQ//7UafMshe6pXxys5Wt5QZ/u7e3VGBQvg3RokDhlomjr1lRx9AAbUAEzCCvBVcEAAAALQZokbEP//eEAOKAA
AAAIQZ5CeId/AekAAAAIAZ5hdEN/AmoAAAAIAZ5jakN/AmsAAAAgQZpoS6hCEFohzwPwCCgfgI4FYB/wPwCAAId//IQA3YEAAAANQZ6GRREsP//z6Ny1mQAA
AAsBnqV0Q3/z/79C4QAAAAgBnqdqQ38CagAAABBBmqlJqEFsmUwIb//6WAG1AAAANGWIggAEv/7bW/MsqlKKrQ5G+jCS/XDqy93CpQNGUM8t0tds9M6jm9LF
RnAD6AAjIOZ2KrkAAAAKQZokbEN/+lgBtQAAAAhBnkJ4h38B6QAAAAgBnmF0Q38CawAAAAgBnmNqQ38CawAAAC5BiJlAS//+9q78yytHC5UuHVl7s1Hy6Elz
CapbVcsfFvkbfgcrAMGAB7AxuJ7vAAAAD0GaiUnhClJlMCG/+lgBtQAAAApBnqdFNEw7/wHpAAAACAGexnRDfwJrAAAACAGeyGpDfwJqAAAEAm1vb3YAAABs
bXZoZAAAAAAAAAAAAAAAAAAAA+gAAAfQAAEAAAEAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAAAAAQAAAAAAAAAAAAAAAAAAQAAAAAAAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAAIAAANRdHJhawAAAFx0a2hkAAAAAwAAAAAAAAAAAAAAAQAAAAAAAAfQAAAAAAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAAAAAQAA
AAAAAAAAAAAAAAAAQAAAAACgAAAAeAAAAAAAJGVkdHMAAAAcZWxzdAAAAAAAAAABAAAH0AAACAAAAQAAAAACyW1kaWEAAAAgbWRoZAAAAAAAAAAAAAAAAAAA
KAAAAFAAVcQAAAAAAC1oZGxyAAAAAAAAAAB2aWRlAAAAAAAAAAAAAAAAVmlkZW9IYW5kbGVyAAAAAnRtaW5mAAAAFHZtaGQAAAABAAAAAAAAAAAAAAAkZGlu
ZgAAABxkcmVmAAAAAAAAAAEAAAAMdXJsIAAAAAEAAAI0c3RibAAAAMBzdHNkAAAAAAAAAAEAAACwYXZjMQAAAAAAAAABAAAAAAAAAAAAAAAAAAAAAACgAHgA
SAAAAEgAAAAAAAAAAQxMYXZjIGxpYngyNjQAAAAAAAAAAAAAAAAAAAAAAAAAABj//wAAADZhdmNDAWQACv/hABlnZAAKrNlChH5cBEAAAAMAQAAABQPEiWWA
AQAGaOvhEsiw/fj4AAAAABBwYXNwAAAAAQAAAAEAAAAUYnRydAAAAAAAABFYAAARWAAAABhzdHRzAAAAAAAAAAEAAAAUAAAEAAAAABhzdHNzAAAAAAAAAAIA
AAABAAAACwAAAKhjdHRzAAAAAAAAABMAAAABAAAIAAAAAAEAABQAAAAAAQAACAAAAAABAAAAAAAAAAEAAAQAAAAAAQAAFAAAAAABAAAIAAAAAAEAAAAAAAAA
AQAABAAAAAACAAAIAAAAAAEAABQAAAAAAQAACAAAAAABAAAAAAAAAAEAAAQAAAAAAQAACAAAAAABAAAUAAAAAAEAAAgAAAAAAQAAAAAAAAABAAAEAAAAABxz
dHNjAAAAAAAAAAEAAAABAAAAFAAAAAEAAABkc3RzegAAAAAAAAAAAAAAFAAAAuoAAAAPAAAADAAAAAwAAAAMAAAAJAAAABEAAAAPAAAADAAAABQAAAA4AAAA
DgAAAAwAAAAMAAAADAAAADIAAAATAAAADgAAAAwAAAAMAAAAFHN0Y28AAAAAAAAAAQAAADAAAAA9dWR0YQAAADVtZXRhAAAAAAAAACFoZGxyAAAAAAAAAABt
ZGlyYXBwbAAAAAAAAAAAAAAAAAhpbHN0
"""
TURNED = """
AAAAFGZ0eXBxdCAgAAACAHF0ICAAAAAId2lkZQAAAzFtZGF0AAACrgYF//+q3EXpvebZSLeWLNgg2SPu73gyNjQgLSBjb3JlIDE2NCByMzEwOCAzMWUxOWY5
IC0gSC4yNjQvTVBFRy00IEFWQyBjb2RlYyAtIENvcHlsZWZ0IDIwMDMtMjAyMyAtIGh0dHA6Ly93d3cudmlkZW9sYW4ub3JnL3gyNjQuaHRtbCAtIG9wdGlv
bnM6IGNhYmFjPTEgcmVmPTMgZGVibG9jaz0xOjA6MCBhbmFseXNlPTB4MzoweDExMyBtZT1oZXggc3VibWU9NyBwc3k9MSBwc3lfcmQ9MS4wMDowLjAwIG1p
eGVkX3JlZj0xIG1lX3JhbmdlPTE2IGNocm9tYV9tZT0xIHRyZWxsaXM9MSA4eDhkY3Q9MSBjcW09MCBkZWFkem9uZT0yMSwxMSBmYXN0X3Bza2lwPTEgY2hy
b21hX3FwX29mZnNldD0tMiB0aHJlYWRzPTEgbG9va2FoZWFkX3RocmVhZHM9MSBzbGljZWRfdGhyZWFkcz0wIG5yPTAgZGVjaW1hdGU9MSBpbnRlcmxhY2Vk
PTAgYmx1cmF5X2NvbXBhdD0wIGNvbnN0cmFpbmVkX2ludHJhPTAgYmZyYW1lcz0zIGJfcHlyYW1pZD0yIGJfYWRhcHQ9MSBiX2JpYXM9MCBkaXJlY3Q9MSB3
ZWlnaHRiPTEgb3Blbl9nb3A9MCB3ZWlnaHRwPTIga2V5aW50PTI1MCBrZXlpbnRfbWluPTEwIHNjZW5lY3V0PTQwIGludHJhX3JlZnJlc2g9MCByY19sb29r
YWhlYWQ9NDAgcmM9Y3JmIG1idHJlZT0xIGNyZj0zMC4wIHFjb21wPTAuNjAgcXBtaW49MCBxcG1heD02OSBxcHN0ZXA9NCBpcF9yYXRpbz0xLjQwIGFxPTE6
MS4wMACAAAAAQWWIhAAQ//7UafMshe6pXxys5Wt5QZ/u7e3HxxqWKyBxiTmCWK4q/6KQiQwl271uvMvhOiaugUEDrMJTbicvlvSdAAAACkGaJGxDf/pYAbUA
AAAIQZ5CeId/AekAAAAIAZ5hdEN/AmoAAAAIAZ5jakN/AmsAAAMtbW9vdgAAAGxtdmhkAAAAAAAAAAAAAAAAAAAD6AAAAfQAAQAAAQAAAAAAAAAAAAAAAAEA
AAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAgAAArl0cmFrAAAAXHRraGQAAAADAAAAAAAAAAAA
AAABAAAAAAAAAfQAAAAAAAAAAAAAAAAAAAAAAAAAAAABAAAAAAAA//8AAAAAAAAAAAAAAAAAAAAAAABAAAAAAKAAAAB4AAAAAAAkZWR0cwAAABxlbHN0AAAA
AAAAAAEAAAH0AAAIAAABAAAAAAIxbWRpYQAAACBtZGhkAAAAAAAAAAAAAAAAAAAoAAAAFAB//wAAAAAALWhkbHIAAAAAbWhscnZpZGUAAAAAAAAAAAAAAAAM
VmlkZW9IYW5kbGVyAAAB3G1pbmYAAAAUdm1oZAAAAAEAAAAAAAAAAAAAACxoZGxyAAAAAGRobHJ1cmwgAAAAAAAAAAAAAAAAC0RhdGFIYW5kbGVyAAAAJGRp
bmYAAAAcZHJlZgAAAAAAAAABAAAADHVybCAAAAABAAABcHN0YmwAAACsc3RzZAAAAAAAAAABAAAAnGF2YzEAAAAAAAAAAQAAAABGRk1QAAACAAAAAgAAoAB4
AEgAAABIAAAAAAAAAAEMTGF2YyBsaWJ4MjY0AAAAAAAAAAAAAAAAAAAAAAAAAAAY//8AAAA2YXZjQwFkAAr/4QAZZ2QACqzZQoR+XARAAAADAEAAAAUDxIll
gAEABmjr4RLIsP34+AAAAAAQcGFzcAAAAAEAAAABAAAAGHN0dHMAAAAAAAAAAQAAAAUAAAQAAAAAFHN0c3MAAAAAAAAAAQAAAAEAAAA4Y3R0cwAAAAAAAAAF
AAAAAQAACAAAAAABAAAUAAAAAAEAAAgAAAAAAQAAAAAAAAABAAAEAAAAABxzdHNjAAAAAAAAAAEAAAABAAAABQAAAAEAAAAoc3RzegAAAAAAAAAAAAAABQAA
AvcAAAAOAAAADAAAAAwAAAAMAAAAFHN0Y28AAAAAAAAAAQAAACQ=
"""
wrong = []


def check(what: str, holds: object, **seen: object) -> None:
    print(
        ("right  " if holds else "WRONG  ") + what,
        json.dumps(seen, ensure_ascii=False)[:700],
        flush=True,
    )
    if not holds:
        wrong.append(what)


def green_png() -> bytes:
    def chunk(name: bytes, body: bytes) -> bytes:
        return (
            struct.pack(">I", len(body))
            + name
            + body
            + struct.pack(">I", zlib.crc32(name + body))
        )

    rows = (b"\0" + b"\0\xff\0" * 48) * 64
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 48, 64, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(rows))
        + chunk(b"IEND", b"")
    )


def main() -> int:
    ask = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ask.add_argument("app")
    ask.add_argument("--device", default="camera-try")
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

    def said(word: str) -> str:
        return next(
            (
                str(x.get("label"))
                for x in phone("look").get("labels") or []
                if str(x.get("label")).startswith(word)
            ),
            "",
        )

    def until(word: str, wanted: str, seconds: float = 20) -> str:
        end, text = time.monotonic() + seconds, ""
        while time.monotonic() < end and not re.search(wanted, text):
            time.sleep(0.5)
            text = said(word)
        return text

    def frames() -> int:
        return int(
            "".join(re.findall(r"frames ([\d,]+)", said("frames"))).replace(",", "")
            or 0
        )

    up = phone("up", args.app, "--minutes", "7")
    check("the app is up", up.get("ok"), message=up.get("message"))
    got = phone("device", "privacy", "grant", "dev.frostline.CameraTry", "camera")
    check("it may use the camera", got.get("ok"), message=got.get("message"))
    phone("relaunch")
    with tempfile.TemporaryDirectory() as folder:

        def show(name: str, body: bytes) -> dict:
            file = Path(folder, name)
            file.write_bytes(body)
            return phone("device", "camera", "set", "--image", str(file))

        got = show("colours.mp4", base64.b64decode(COLOURS))
        check(
            "the video is taken",
            got.get("ok")
            and got.get("video_ms") == 2000
            and got.get("picture") == [160, 120],
            answer=got,
        )
        time.sleep(3)  # longer than the video: it waits for the app's camera
        phone("tap", "Open")
        text = until("first", r"(red \d+, green \d+, blue \d+, white \d+, ){2}red")
        runs = re.findall(r"(\w+) (\d+)", text.removeprefix("first "))
        check(
            "from its first frame, in order, and again",
            [name for name, _ in runs[:9]]
            == ["red", "green", "blue", "white"] * 2 + ["red"],
            seen=text,
        )
        check(
            "half a second each",
            len(runs) > 8 and all(400 <= int(ms) <= 620 for _, ms in runs[:8]),
            ms=[int(ms) for _, ms in runs[:8]],
        )
        before, began = frames(), time.monotonic()
        time.sleep(6)
        after, took = frames(), time.monotonic() - began
        check(
            "thirty frames a second",
            (after - before) / took > 25,
            a_second=round((after - before) / took, 1),
        )

        got = show("turned.mov", base64.b64decode(TURNED))
        text = until("seen", "red/blue [1-9]")
        check(
            "a video filmed on its side stands upright",
            got.get("picture") == [120, 160]
            and "red/blue" in text
            and "blue/red" not in text,
            picture=got.get("picture"),
            seen=text,
        )
        got = show(
            "no-video.mp4", b"\0\0\0\x18ftypisom\0\0\2\0isomiso2" + b"no video" * 64
        )
        now = phone("device", "camera", "status")
        check(
            "a file that is no video is refused, and the last one stays",
            got.get("error") == "usage"
            and "could not play" in str(got.get("message"))
            and now.get("video_ms"),
            message=got.get("message"),
            now=now.get("video_ms"),
        )
        phone("tap", "Count")
        playing = said("kept")
        phone("relaunch")  # the app is killed, and its video with it
        phone("tap", "Count")
        check(
            "one file while it plays, none after the app was killed",
            (playing, said("kept")) == ("kept 1", "kept 0"),
            while_it_plays=playing,
            after=said("kept"),
        )
        got = show("green.png", green_png())
        phone("tap", "Open")  # the app looks for a camera only once
        text = until("seen", "green [1-9]\\d*$")
        check(
            "a picture after a video",
            got.get("ok")
            and "video_ms" not in got
            and re.search(r"green [1-9]\d*$", text),
            seen=text,
        )
    got = phone("device", "camera", "off")
    check(
        "no camera again",
        got.get("mode") == "off" and "video_ms" not in got,
        answer=got,
    )
    phone("down", "--wait")
    print("RESULT " + ("WRONG: " + ", ".join(wrong) if wrong else "right"))
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
