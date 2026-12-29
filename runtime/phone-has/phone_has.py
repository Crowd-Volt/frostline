"""phone_has.py: what an ordinary app asks of an iPhone, asked on a phone that `frostline up` started.

  phone_has.py build --sdk SDK --clang CLANG --ld LD --out DIR   builds DIR/PhoneHas.app from PhoneHas.m
  phone_has.py ask APP [WORD ...] [--device NAME] [--frostline CMD] [--offline]

Each WORD (location button snapshot voices thumbs picker apple; all of them without one) starts the app and compares its "HAS ..." lines with
what an iPhone has to say (written down by hand below, from Apple's documents). A line that differs is printed, and the exit code is 1. `snapshot` draws a map, so it needs
the internet (--offline leaves it out). It needs Apple's SDK and a phone, so no pull request's check runs it."""

import argparse
import json
import plistlib
import re
import struct
import subprocess
import sys
import time
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
BUNDLE = "dev.frostline.phonehas"
FRAMEWORKS = (
    "UIKit Foundation CoreFoundation CoreGraphics CoreLocation CoreLocationUI MapKit "
    "PhotosUI AVFoundation AVFAudio QuickLookThumbnailing AuthenticationServices"
)
INFO = {
    "CFBundleIdentifier": BUNDLE,
    "CFBundleExecutable": "PhoneHas",
    "CFBundleName": "PhoneHas",
    "CFBundlePackageType": "APPL",
    "CFBundleVersion": "1",
    "CFBundleShortVersionString": "1.0",
    "MinimumOSVersion": "17.0",
    "UIDeviceFamily": [1],
    "LSRequiresIPhoneOS": True,
    "CFBundleSupportedPlatforms": ["iPhoneSimulator"],
    "DTPlatformName": "iphonesimulator",
    "UILaunchScreen": {},
    "NSLocationWhenInUseUsageDescription": "PhoneHas shows where the phone is.",
    "NSLocationAlwaysAndWhenInUseUsageDescription": "PhoneHas shows where the phone is.",
}
PLACE = "37.3349,-122.0090"
FIX = r"location\.fix 37\.3349 -122\.0090"


def build(args):
    app = Path(args.out) / "PhoneHas.app"
    app.mkdir(parents=True, exist_ok=True)
    code = Path(args.out) / "PhoneHas.o"
    subprocess.run(
        [args.clang, "-target", "arm64-apple-ios17.0-simulator", "-isysroot", args.sdk]
        # the SDK of iOS 27 keeps parts of UIKit there; an older one has no such folder, which is no error
        + ["-iframework", args.sdk + "/System/Library/SubFrameworks"]
        + ["-fobjc-arc", "-O1", "-Wall", "-Wextra", "-Wno-unused-parameter"]
        + ["-c", "-o", str(code), str(HERE / "PhoneHas.m")],
        check=True,
    )
    link = [args.ld, "-execute", "-arch", "arm64", "-syslibroot", args.sdk]
    link += ["-platform_version", "ios-simulator", "17.0", "26.5", "-adhoc_codesign"]
    link += ["-o", str(app / "PhoneHas"), str(code), "-lSystem", "-lobjc"]
    for name in FRAMEWORKS.split():
        link += ["-framework", name]
    subprocess.run(link, check=True)
    (app / "Info.plist").write_bytes(plistlib.dumps(INFO))
    print(app)


class Phone:
    def __init__(self, args):
        self.args, self.wrong = args, []

    def do(self, *words, ok=True):
        done = subprocess.run(
            [*self.args.frostline.split(), *words, "--device", self.args.device],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
        )
        if ok and done.returncode:
            said = (done.stdout + done.stderr).strip()[-300:]
            self.wrong.append(f"frostline {' '.join(words)}: {said}")
        return done.stdout

    def up(self, *words, more=()):
        start = ["up", self.args.app, "--json", *more]
        for word in words:
            start += ["--app-arg", word]
        self.do(*start)

    def lines(self):
        log = self.do("logs", "--native", "--tail", "2000", ok=False)
        return re.findall(r'HAS ([^"\n]*)', log)

    def wait(self, *patterns, seconds=20, after=0):
        """each pattern is a whole line of the app within SECONDS, past its first AFTER lines; the lines that were there"""
        end = time.monotonic() + seconds
        while True:
            seen = self.lines()[after:]
            open_ = [p for p in patterns if not any(re.fullmatch(p, x) for x in seen)]
            if not open_ or time.monotonic() > end:
                break
            time.sleep(1)
        self.wrong += [f"no line {p!r} in {seconds} s; there are {seen}" for p in open_]
        return seen


def location(phone):
    """The right given by a command before the app asks: heard at once, there at the next start, taken away again."""
    phone.up("location", more=("--clear-state", "--location", PLACE))
    phone.wait("location.first 0")
    for change, status in (("grant", 4), ("revoke", 2)):
        phone.do("device", "privacy", change, BUNDLE, "location")
        phone.wait(f"location.now {status}")
        phone.do("relaunch")
        phone.wait(f"location.first {status}", *([FIX] if status == 4 else []))
    phone.do("device", "privacy", "grant", BUNDLE, "location-always")
    phone.wait("location.now 3")
    phone.do("down", "--wait")
    phone.up("location")   # nobody set a place: the right alone makes none up
    seen = phone.wait("location.first 3", "location.error kCLErrorDomain 0")
    if any(x.startswith("location.fix") for x in seen):
        phone.wrong.append("a place that nobody set")


def button(phone):
    phone.up("button", more=("--clear-state", "--location", PLACE))
    phone.wait(r"button\.size 20\d 5\d")
    phone.do("tap", "Current Location")
    phone.wait("button.tapped")


def snapshot(phone):
    """On a phone that never showed a map. Without the region's data the picture is Apple's empty grid, which has 55 of these colours; the
    map itself has some 500."""
    phone.args.device = f"map-{int(time.time())}"   # a name nobody had: a map's data stays with its phone
    phone.up("snapshot")
    phone.wait(r"snapshot 200x200 colours ([2-9]\d\d|\d{4,})", seconds=60)


def voices(phone):
    """Three times: the list of voices comes back when the app is started again, and at the second start of the same phone."""
    for more in (("--clear-state",), ()):
        phone.up("voices", more=more)
        phone.wait(r"voices [1-9]\d* en-US (?!none).+")
        phone.wait(r"voices\.sound frames [1-9]\d+ loud", seconds=60)
        if more:
            before = len(phone.lines())
            phone.do("relaunch")
            phone.wait(r"voices [1-9]\d* en-US (?!none).+", after=before)
            phone.wait(r"voices\.sound frames [1-9]\d+ loud", seconds=60, after=before)
        phone.do("down", "--wait")


def thumbs(phone):
    phone.up("thumbs")
    small = [rf"thumbs\.{x} \d+x64 colours ([3-9]|\d\d+)" for x in ("png", "pdf", "txt")]
    phone.wait(*small, seconds=30)


def picker(phone):
    """A photo of ours in the library, picked in the system's picker, reaches an app without a right to the library."""
    picture = Path(phone.args.app).resolve().parent / "phone-has.png"
    row = b"\0" + b"".join(bytes((x % 256, 90, 255 - x % 256)) for x in range(400))
    parts = [b"\x89PNG\r\n\x1a\n"]
    for kind, body in (
        (b"IHDR", struct.pack(">IIBBBBB", 400, 300, 8, 2, 0, 0, 0)),
        (b"IDAT", zlib.compress(row * 300)),
        (b"IEND", b""),
    ):
        parts.append(struct.pack(">I", len(body)) + kind + body)
        parts.append(struct.pack(">I", zlib.crc32(kind + body)))
    picture.write_bytes(b"".join(parts))
    phone.up("picker", more=("--clear-state",))
    phone.do("device", "media", "add", str(picture))
    phone.do("relaunch")
    phone.wait("presented PHPickerViewController")
    for _ in range(4):   # until the picker has read the library: one wait of 5 s was too short once in eleven
        time.sleep(5)
        if "picker 1 picked" in phone.lines():
            break
        phone.do("tap", "66", "378")   # the first photo of the first row
    phone.wait("picker 1 picked", r"picker\.image 400x300 colours \d+")


def apple(phone):
    """Its logo is a page of a PDF of iOS's own. Without that page the framework ends the app that shows the button."""
    phone.up("apple")
    phone.wait(r"apple\.button 240x48 colours ([5-9]|\d\d+)")
    if "Sign in with Apple" not in phone.do("look"):
        phone.wrong.append("no button on the screen")


ASK = {
    "location": location,
    "button": button,
    "snapshot": snapshot,
    "voices": voices,
    "thumbs": thumbs,
    "picker": picker,
    "apple": apple,
}


def ask(args):
    wrong, name = 0, args.device
    if unknown := [w for w in args.words if w not in ASK]:
        sys.exit(f"no such word: {' '.join(unknown)} (there are {' '.join(ASK)})")
    for word in args.words or ASK:
        if word == "snapshot" and args.offline:
            continue
        phone = Phone(args)
        ASK[word](phone)
        phone.do("down", "--wait", ok=False)
        args.device = name
        wrong += bool(phone.wrong)
        print(json.dumps({"asked": word, "right": not phone.wrong, "wrong": phone.wrong}))
    return 1 if wrong else 0


def main():
    top = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    subs = top.add_subparsers(dest="what", required=True)
    b = subs.add_parser("build")
    for name in ("--sdk", "--clang", "--ld", "--out"):
        b.add_argument(name, required=True)
    a = subs.add_parser("ask")
    a.add_argument("app")
    a.add_argument("words", nargs="*", metavar="WORD", help=" ".join(ASK))
    a.add_argument("--device", default="phone-has")
    a.add_argument("--frostline", default="frostline")
    a.add_argument("--offline", action="store_true")
    args = top.parse_args()
    return build(args) if args.what == "build" else ask(args)


if __name__ == "__main__":
    sys.exit(main())
