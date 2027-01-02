#!/usr/bin/env python3
"""sound_try.py SoundTry.app [--device NAME] [--keep DIR]: does a recording's video have the app's sound, at the right moment? On a machine
with Frostline and ffmpeg.

The app (SoundTry/, built with `flb build`) beeps for 0.3 s whenever its square jumps. Takes as `record` makes them by default and with
--native, with two jumps in each. Checked, each with a line and a word:
  sound          the video has a sound track, and two beeps in it
  together       each beep begins within 0.2 s of its jump in the picture
and with --touches, in both ways:
  the finger     a dot on the button at each tap, and none a second later
Exit 0 when all hold. It starts and ends the device NAME (sound-try), and touches no other."""

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

TOGETHER_S = 0.2
wrong = []


def check(what: str, holds: object, **seen: object) -> None:
    print(("right  " if holds else "WRONG  ") + what, json.dumps(seen)[:700], flush=True)
    if not holds:
        wrong.append(what)


def ffmpeg(video: Path, *words: str) -> str:
    argv = ["ffmpeg", "-v", "info", "-i", str(video), *words, "-f", "null", "-"]
    return subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=100).stderr


def apart(times: list[float]) -> list[float]:
    """the first of each group of TIMES that lie closer than half a second"""
    return [t for i, t in enumerate(times) if not i or t - times[i - 1] > 0.5]


def main() -> int:
    ask = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ask.add_argument("app")
    ask.add_argument("--device", default="sound-try")
    ask.add_argument("--keep", help="a folder for the two videos")
    args = ask.parse_args()
    base = ["frostline", "--device", args.device]

    def phone(*words: str) -> dict:
        done = subprocess.run([*base, *words, "--json"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=200)
        try:
            return json.loads(done.stdout.strip().splitlines()[-1])
        except (IndexError, ValueError):
            return {"ok": False, "message": (done.stdout + done.stderr)[-400:]}

    def dots(name: str, video: Path, said: dict, beeps: list[float]) -> None:
        """the place of the last tap, as it looks at each beep, and a second after it"""
        x, y = last.get("tap") or (0, 0)
        wide = int(re.search(r"Video: .* (\d+)x\d+", ffmpeg(video, "-frames:v", "1")).group(1))
        scale = wide / 402  # this app is tried on the default phone
        seen = []
        for beep in beeps:
            row = []
            for at in (beep + 0.03, beep + 1.0):
                # beside the button's letters, inside the dot: 14 points above its middle
                crop = f"crop=2:2:{round(x * scale)}:{round((y - 14) * scale)}"
                argv = ["ffmpeg", "-v", "error", "-ss", f"{at:.3f}", "-i", str(video), "-frames:v", "1", "-vf", crop, "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
                row.append(list(subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=100).stdout[:3]))
            seen.append(row)
        check(f"{name}: the finger", len(seen) == 2 and all(len(a) == 3 and max(a) < 235 and b and min(b) > 245 for a, b in seen), at_the_tap_and_after=seen, fingers=said.get("fingers"))

    last: dict = {}
    with tempfile.TemporaryDirectory(prefix="sound-try-") as tmp:
        try:
            up = phone("up", args.app, "--minutes", "10")
            check("the app is up", up.get("ok"), message=up.get("message"))
            phone("tap", "Jump", "--settle")  # the first one starts the sound
            for name, more in (("default", []), ("native", ["--native"]), ("dots", ["--touches"]), ("native-dots", ["--native", "--touches"])):
                out = Path(tmp) / name
                argv = [*base, "record", str(out), "--seconds", "5", "--video", *more, "--json"]
                take = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True)
                for wait in (1.5, 1.2):
                    time.sleep(wait)
                    last.update(phone("tap", "Jump"))
                said = json.loads((take.communicate(timeout=200)[0].strip().splitlines() or ["{}"])[-1])
                video = out / "video.mp4"
                if not video.is_file():
                    check(f"{name}: a video", False, said={k: said.get(k) for k in ("message", "why", "encode_status")})
                    continue
                if args.keep:
                    shutil.copyfile(video, Path(args.keep) / f"{name}.mp4")
                heard = [float(x) for x in re.findall(r"silence_end: ([\d.]+)", ffmpeg(video, "-vn", "-af", "silencedetect=n=-30dB:d=0.1"))]
                # the last quiet stretch ends with the track, not with a beep
                loud = [float(x) for x in re.findall(r"silence_start: ([\d.]+)", ffmpeg(video, "-vn", "-af", "silencedetect=n=-30dB:d=0.1"))]
                beeps = [t for t in heard if any(t < s < t + 0.6 for s in loud)]
                shown = ffmpeg(video, "-an", "-vf", "select='gt(scene,0.004)',showinfo", "-fps_mode", "passthrough")
                if "--touches" in more:
                    dots(name, video, said, beeps)
                    continue
                jumps = apart([float(x) for x in re.findall(r"pts_time:([\d.]+)", shown)])
                check(f"{name}: sound", len(beeps) == 2, beeps=beeps, audio=said.get("audio"))
                check(f"{name}: together", len(jumps) == len(beeps) == 2 and all(abs(a - b) < TOGETHER_S for a, b in zip(beeps, jumps)), beeps=beeps, jumps=jumps)
        finally:
            phone("down")
    print(f"{len(wrong)} wrong" if wrong else "all right", flush=True)
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
