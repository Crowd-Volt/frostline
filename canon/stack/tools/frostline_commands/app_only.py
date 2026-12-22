"""Whether `relaunch` may replace the app's process alone, and DisplayHost's word that it did."""

import argparse
import contextlib
import hashlib
import os
import plistlib
import re
import struct
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import frostline_runs as FRU
import frostline_test as FT

from .host import Host
from .specs import RelaunchArgs

EXTENSIONS = ("PlugIns", "Extensions")
INPUTS = 65536  # what the resident's request log holds in one generation (resident-worker/ctrlridlog.go, ridMaxIDs)
INPUT_RESULT = re.compile(r"frostline-plan-result-(\d{1,9})\.json")
READY, DONE = (
    "app-only.ready",
    "app-only.done",
)  # DisplayHost's (launcher.c); both are below 200 bytes


def why_not(
    host: Host, s: dict, a: RelaunchArgs | argparse.Namespace, fr: Path, old: int | None
) -> str | None:
    """why this call, or the device as it is now, needs the device's services started again with the app; None when replacing the
    app's process alone gives the same result, as long as a new build has the same Setup"""
    if getattr(a, "clear_state", False):
        return "--clear-state starts from an empty device state"
    if not old:
        return "the app was not running"
    if not host._device_host(s):
        return "the session runs without the device host"
    display = (FRU.read_guest_json(fr / READY, 4096) or {}).get("provider_pid")
    if not isinstance(display, int) or display <= 0:
        return "this device cannot replace its app alone"
    with contextlib.suppress(OSError, ValueError, StopIteration):
        held = len(os.listdir(f"/proc/{display:d}/fd"))
        limits = Path(f"/proc/{display:d}/limits").read_text().splitlines()
        most = next(
            int(row.split()[3]) for row in limits if row.startswith("Max open files")
        )
        if held > 0.75 * most:
            return f"the display service holds {held:d} of its {most:d} files"
    if host.FRAME.frame_step_hold(host._frame_cli(), s):
        return "the device's frames are frozen or being stepped, and an app does not start on a clock that stands still"
    if turned(fr):
        return "the screen was turned, and an app replaced alone would get its touches turned too"
    if FRU.read_guest_file(fr / "privacy-status", 512):
        return "a permission was changed on this device, and the services that answer for it start again"
    sent = inputs(fr)
    if sent > 0.75 * INPUTS:
        return (
            f"{sent:d} of the {INPUTS:d} inputs a device takes in one launch are used"
        )
    return None


@dataclass(frozen=True)
class Setup:
    """what a device's services are set up from in a build of an app"""

    bundle: str | None
    info: bytes
    extensions: dict[str, str]
    entitlements: list[bytes]


def setup(app: Path) -> Setup | str:
    """APP's, or why it cannot be read"""
    try:
        info = (app / "Info.plist").read_bytes()
        keys = plistlib.loads(info)
        return Setup(
            keys.get("CFBundleIdentifier"),
            info,
            extension_files(app),
            entitlements(app / keys["CFBundleExecutable"]),
        )
    except (OSError, ValueError, KeyError, struct.error) as e:
        return f"the build could not be read ({e})"


def running(s: dict) -> Setup | str:
    """that of the build session S runs. Read before a new build is staged, which takes its place"""
    now = s.get("app") or {}
    if not now.get("dir") or not now.get("app_name"):
        return "the session does not name the build it runs"
    return setup(Path(now["dir"]) / "expanded" / now["app_name"])


def turned(fr: Path) -> bool:
    """whether this generation's screen was turned: DisplayHost goes on turning the touches after it replaced the app, so a tap
    lands elsewhere (measured: 10 of 10). `device rotate` leaves device-orientation; an app that turns itself, scene-orientation"""
    if FRU.read_guest_file(fr / "device-orientation", 64):
        return True
    scene = FRU.read_guest_file(fr / "scene-orientation", 64).split()
    return bool(scene) and scene[0] != b"1"


def inputs(fr: Path) -> int:
    """how many inputs this generation took: the number of the newest result DisplayHost kept"""
    folder = FRU.open_guest_dir(fr)
    if folder is None:
        return 0
    try:
        return max(
            (int(m[1]) for m in map(INPUT_RESULT.fullmatch, os.listdir(folder)) if m),
            default=0,
        )
    finally:
        os.close(folder)


def changed(was: Setup | str, new: Setup | str) -> str | None:
    """what differs between two builds that a device's services are set up from, or None"""
    if isinstance(was, str) or isinstance(new, str):
        return was if isinstance(was, str) else str(new)
    if was.bundle != new.bundle:
        return f"another bundle id ({was.bundle} -> {new.bundle})"
    if was.info != new.info:
        return "Info.plist changed"
    if was.extensions != new.extensions:
        return "an app extension changed"
    return "the entitlements changed" if was.entitlements != new.entitlements else None


def extension_files(root: Path) -> dict[str, str]:
    """every file of the app's extensions with its digest (a link: where it points)"""
    found = {}
    for f in (f for folder in EXTENSIONS for f in (root / folder).rglob("*")):
        if f.is_symlink():
            found[str(f.relative_to(root))] = "-> " + os.readlink(f)
        elif f.is_file():
            with f.open("rb") as data:
                found[str(f.relative_to(root))] = hashlib.file_digest(
                    data, "sha256"
                ).hexdigest()
    return found


def entitlements(exe: Path) -> list[bytes]:
    """what the runtime reads as an executable's entitlements: the __TEXT,__entitlements section and the code signature's
    entitlement blobs (slot 5 XML, slot 7 DER) of the arm64 slice. ValueError when it is not a Mach-O file."""
    m = FT._macho_slice(exe.read_bytes())
    if not m:
        raise ValueError(f"{exe.name} is not an arm64 Mach-O file")
    return list(_entitlement_parts(m))


def _entitlement_parts(m: bytes) -> Iterator[bytes]:
    off = 32
    for _ in range(struct.unpack_from("<I", m, 16)[0]):
        cmd, size = struct.unpack_from("<II", m, off)
        if (
            cmd == 0x19 and m[off + 8 : off + 24].rstrip(b"\0") == b"__TEXT"
        ):  # LC_SEGMENT_64
            for k in range(struct.unpack_from("<I", m, off + 64)[0]):
                sec = off + 72 + 80 * k
                if m[sec : sec + 16].rstrip(b"\0") == b"__entitlements":
                    length, start = struct.unpack_from("<QI", m, sec + 40)
                    yield b"section:" + m[start : start + length]
        elif cmd == 0x1D:  # LC_CODE_SIGNATURE
            start, length = struct.unpack_from("<II", m, off + 8)
            blob = m[start : start + length]
            if len(blob) >= 12 and struct.unpack_from(">I", blob)[0] == 0xFADE0CC0:
                for i in range(struct.unpack_from(">I", blob, 8)[0]):
                    kind, at = struct.unpack_from(">II", blob, 12 + 8 * i)
                    if kind in (5, 7):
                        yield (
                            b"slot%d:" % kind
                            + blob[at : at + struct.unpack_from(">I", blob, at + 4)[0]]
                        )
        if size < 8:
            raise ValueError("a damaged load command")
        off += size


def replaced(fr: Path) -> dict[str, Any]:
    """DisplayHost's word on the last app it replaced in this generation, {} for none"""
    return FRU.read_guest_json(fr / DONE, 4096) or {}
