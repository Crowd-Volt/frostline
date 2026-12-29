"""Apple's own reason, when iOS itself ends an app before its first screen.

iOS 27 ends an app that was built with the iOS 27 SDK and takes up no scene: UIKit runs into a trap, in a function that is named after
the rule. The phone's log holds the address of the trap and nothing else, so `up` could only say that the app was gone. The library
keeps the names of its functions, so the one at that address is looked up in it, and the sentence is said for that function and no other.

frostline_core._how_app_ended asks reason() once and keeps the answer in the record of the end (app_exit, `ended_by_ios`);
frostline_runs.app_ended says it for `up`, relaunch, status and run show.
"""

import os
import plistlib
import re
import stat
import struct
from collections.abc import Iterator
from contextlib import suppress
from pathlib import Path

RULE = "_UIApplicationEvaluateRuntimeIssueForNoSceneLifecycleAdoption"
UIKIT = "/System/Library/PrivateFrameworks/UIKitCore.framework/UIKitCore"
KEY = "UIApplicationSceneManifest"
CACHE = "dyld_sim_shared_cache_arm64"
# the core's two lines about a trap: the thread and where it was, the thread and whose it is
TRAP = re.compile(
    r"^darling: native-fault tid=([0-9]{1,10}) signal=5 code=[0-9]{1,10} pc=0x([0-9A-Fa-f]{1,16}) ",
    re.M,
)
WHOSE = re.compile(
    r"^darling: native-fault-addr tid=([0-9]{1,10}) pid=([0-9]{1,10}) ", re.M
)
MOST_TRAPS = 8  # an app that ends has one; a log full of such lines is not looked up line by line
MOST_PLIST = 4 << 20
# an iOS library cache has far fewer of each; the folder is named by a record that the phone can write, so nothing in it is taken as a size
MOST_PARTS, MOST_IMAGES, MOST_COMMANDS, MOST_NAMES = 64, 1 << 16, 1 << 12, 1 << 22

ENDED = "iOS 27 itself ended it: an app built with the iOS 27 SDK has to use scenes, "
WITHOUT = f"and the Info.plist of this one has no {KEY}"
WITH = f"and this one took up none, though its Info.plist has {KEY}"
UNREAD = f"and this one took up none: look for {KEY} in its Info.plist"
MEND = f"add {KEY} to the app's Info.plist, with a scene delegate that makes the window, and build the app again"
HINT = f"{MEND}. Or start it without --runtime: iOS 26 does not ask an app for scenes"
# beside the command that starts the app without --runtime
ON_26 = f"iOS 26 does not ask an app for scenes. For iOS 27, {MEND}"


def traps(log: str, pid: int) -> list[int]:
    """The addresses of the traps that LOG, a phone's, tells of in process PID."""
    own = {str(pid)} | {t for t, p in WHOSE.findall(log) if p == str(pid)}
    return [int(at, 16) for thread, at in TRAP.findall(log) if thread in own]


class _Library:
    """The files of an iOS library cache, read by address. Only plain files are read, never mapped: one that shrinks meanwhile gives
    fewer bytes and no signal."""

    def __init__(self, folder: Path) -> None:
        self.maps: list[tuple[int, int, int, int]] = []
        self.files: list[int] = []
        names = sorted(
            p.name
            for p in folder.iterdir()
            if p.name == CACHE
            or (p.name.startswith(CACHE + ".") and p.name[len(CACHE) + 1 :].isdigit())
        )
        if CACHE not in names or len(names) > MOST_PARTS:
            raise ValueError(f"{folder} holds no library cache")
        try:
            for name in names:
                self._add(folder / name)
        except BaseException:
            self.close()
            raise
        self.main = self.files[0]

    def _add(self, path: Path) -> None:
        f = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        self.files.append(f)
        head = os.pread(f, 24, 0) if stat.S_ISREG(os.fstat(f).st_mode) else b""
        if head[:16] != b"dyld_v1   arm64\0":
            raise ValueError(f"{path.name} is no library cache")
        at, count = struct.unpack_from("<II", head, 16)
        if count > MOST_PARTS:
            raise ValueError(f"{path.name} has too many parts")
        for i in range(count):
            self.maps.append((*struct.unpack("<QQQ", os.pread(f, 24, at + 32 * i)), f))

    def close(self) -> None:
        while self.files:
            os.close(self.files.pop())

    def read(self, address: int, size: int) -> bytes:
        for start, length, at, f in self.maps:
            if start <= address and address + size <= start + length:
                return os.pread(f, size, at + address - start)
        raise ValueError(f"0x{address:x} is in no part of the library cache")

    def header(self, image: str) -> int:
        """The address of IMAGE's header."""
        at, count = struct.unpack("<II", os.pread(self.main, 8, 0x1C0))
        want = image.encode() + b"\0"
        if count > MOST_IMAGES:
            raise ValueError("the library cache has too many images")
        for address, _time, _inode, name, _pad in struct.iter_unpack(
            "<QQQII", os.pread(self.main, 32 * count, at)
        ):
            if os.pread(self.main, len(want), name) == want:
                return address
        raise ValueError(f"the library cache has no {image}")

    def commands(self, header: int) -> Iterator[tuple[int, bytes]]:
        count, size = struct.unpack("<II", self.read(header + 16, 8))
        if count > MOST_COMMANDS:
            raise ValueError("the image has too many commands")
        block, at = self.read(header + 32, size), 0
        for _ in range(count):
            kind, length = struct.unpack_from("<II", block, at)
            yield kind, block[at : at + length]
            at += length


def function_at(folder: Path, image: str, address: int) -> str | None:
    """The name of IMAGE's function that holds ADDRESS, from the library cache in FOLDER; None when IMAGE does not hold it."""
    library = _Library(folder)
    try:
        return _function_in(library, image, address)
    finally:
        library.close()


def _function_in(library: _Library, image: str, address: int) -> str | None:
    header = library.header(image)
    text = link = table = None
    for kind, body in library.commands(header):
        if kind == 0x19:  # LC_SEGMENT_64
            name = body[8:24].rstrip(b"\0")
            where = struct.unpack_from("<QQQ", body, 24)
            text = where if name == b"__TEXT" else text
            link = where if name == b"__LINKEDIT" else link
        elif kind == 2:  # LC_SYMTAB
            table = struct.unpack_from("<IIII", body, 8)
    if not (text and link and table and text[0] <= address < text[0] + text[1]):
        return None
    if table[1] > MOST_NAMES:
        raise ValueError(f"{image} has too many names")
    base, (symbols, count, strings, _size) = link[0] - link[2], table
    best = (0, 0)
    for name_at, kind, _section, _more, value in struct.iter_unpack(
        "<IBBHQ", library.read(base + symbols, 16 * count)
    ):
        # a name of a section of this image; the debugger's own entries have a bit of 0xe0
        if kind & 0xEE == 0x0E and best[0] < value <= address:
            best = (value, name_at)
    if not best[0]:
        return None
    name = library.read(base + strings + best[1], 256)
    return name.split(b"\0", 1)[0].decode("utf-8", "replace")


def _info(app: Path | None) -> dict[str, object] | None:
    """The Info.plist of the app in the folder APP; None when it cannot be read."""
    info: object = None
    if app is not None:
        with suppress(OSError, ValueError, plistlib.InvalidFileException):
            with open(app / "Info.plist", "rb") as f:
                info = plistlib.loads(f.read(MOST_PLIST))
    return info if isinstance(info, dict) else None


def runs_on_26(app: Path | None) -> bool:
    """Whether the app in the folder APP says that it runs on iOS 26: its lowest iOS is no later one."""
    lowest = str((_info(app) or {}).get("MinimumOSVersion") or "").split(".")[0]
    return lowest.isdecimal() and int(lowest) <= 26


def sentence(app: Path | None) -> str:
    """What iOS asks of the app in the folder APP and did not find."""
    info = _info(app)
    if info is None:
        return ENDED + UNREAD
    return ENDED + (WITH if info.get(KEY) else WITHOUT)


def reason(
    log: str, pid: int, folder: Path | None, app: Path | None
) -> dict[str, str] | None:
    """{why, hint} when iOS ended app process PID by the rule for scenes, else None; `on_26` with them when the app runs on iOS 26 too.
    LOG: the phone's log. FOLDER: the library cache the phone runs. APP: the app's folder."""
    if folder is None:
        return None
    for address in dict.fromkeys(traps(log, pid)[:MOST_TRAPS]):
        with suppress(OSError, ValueError, struct.error):
            if RULE in (function_at(folder, UIKIT, address) or ""):
                said = {"why": sentence(app), "hint": HINT}
                return {**said, "on_26": ON_26} if runs_on_26(app) else said
    return None
