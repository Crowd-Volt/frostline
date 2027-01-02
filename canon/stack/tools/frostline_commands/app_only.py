"""Whether `relaunch` may replace the app's process alone, and DisplayHost's word that it did.

DisplayHost stays, and with it everything it keeps in the frames folder and in memory. PR #43 has the list of all of it: what it
resets for the new app, what stays on purpose, and what makes the services start again (why_not)."""

import argparse
import contextlib
import hashlib
import json
import os
import plistlib
import re
import struct
from collections.abc import Iterable, Iterator
from itertools import chain
from pathlib import Path
from typing import Any

import frostline_runs as FRU

from .host import Host
from .launch_specs import RelaunchArgs

EXTENSIONS = ("PlugIns", "Extensions")
INPUTS = 65536  # what the resident's request log holds in one generation (resident-worker/ctrlridlog.go, ridMaxIDs)
INPUT_RESULT = re.compile(r"frostline-plan-result-(\d{1,9})\.json")
SESSION_FIELD = "services_setup"  # the session record: running()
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
    if getattr(a, "app_arguments", None) or s.get("start_arguments"):
        return "an app replaced alone starts with the arguments of the one before"
    if not host._device_host(s):
        return "the session runs without the device host"
    display = (FRU.read_guest_json(fr / READY, 4096) or {}).get("provider_pid")
    if not isinstance(display, int) or display <= 0:
        return "this device cannot replace its app alone"
    with contextlib.suppress(OSError, ValueError, StopIteration):
        here = FRU.numbered_here(s, display)
        held = len(os.listdir(f"/proc/{here:d}/fd"))
        limits = Path(f"/proc/{here:d}/limits").read_text().splitlines()
        most = next(
            int(row.split()[3]) for row in limits if row.startswith("Max open files")
        )
        if held > 0.75 * most:
            return f"the display service holds {held:d} of its {most:d} files"
    if host.FRAME.frame_step_hold(host._frame_cli(), s):
        return "the device's frames are frozen or being stepped, and an app does not start on a clock that stands still"
    if FRU.read_guest_file(fr / "scene-foreground", 64)[:1] == b"0":
        return "the app is behind the home screen or the lock screen, and an app replaced alone would be shown but take no input"
    if prompted(fr):
        return "a system prompt is on the screen, and it would stay over an app replaced alone"
    if FRU.read_guest_file(fr / "scene-regions", 4096).strip():
        return "the screen's regions were changed on this device, and a new app starts with those of the launch"
    if turned(host, s, fr):
        return "the screen was turned, and an app replaced alone would get its touches turned too"
    if FRU.read_guest_file(fr / "privacy-status", 512):
        return "a permission was changed on this device, and the services that answer for it start again"
    sent = inputs(fr)
    if sent > 0.75 * INPUTS:
        return (
            f"{sent:d} of the {INPUTS:d} inputs a device takes in one launch are used"
        )
    return None


PARTS = {
    "info": "Info.plist or a translation of it changed",
    "extensions": "an app extension changed",
    "entitlements": "the entitlements changed",
}


def setup(app: Path) -> dict[str, str] | str:
    """what a device's services are set up from in a build of an app: its bundle id, and a digest of each of PARTS. Or why it
    cannot be read"""
    try:
        keys = plistlib.loads((app / "Info.plist").read_bytes())
        rights = b"\0".join(entitlements(app / keys["CFBundleExecutable"]))
        files = json.dumps(sorted(extension_files(app).items())).encode()
        return {
            "bundle": str(keys.get("CFBundleIdentifier")),
            "info": hashlib.sha256(
                json.dumps(sorted(info_files(app).items())).encode()
            ).hexdigest(),
            "extensions": hashlib.sha256(files).hexdigest(),
            "entitlements": hashlib.sha256(rights).hexdigest(),
        }
    except (OSError, ValueError, KeyError, struct.error) as e:
        return f"the build could not be read ({e})"


def staged(
    folder: str | None, name: str | None, known: dict[str, str] | str = ""
) -> dict[str, str] | str:
    """the setup of the build in a staged app's FOLDER, with the digest of its receipt, which names every byte of it. KNOWN is
    one that was read before: the same receipt is the same build"""
    if not folder or not name:
        return "the session does not name the build it runs"
    try:
        receipt = (Path(folder) / "receipt.json").read_bytes()
    except OSError as e:
        return f"the build could not be read ({e})"
    digest = hashlib.sha256(receipt).hexdigest()
    if isinstance(known, dict) and known.get("receipt") == digest:
        return known
    found = setup(Path(folder) / "expanded" / name)
    return found if isinstance(found, str) else found | {"receipt": digest}


def running(s: dict) -> dict[str, str] | str:
    """the setup of the build session S's services were started from. A relaunch keeps it in the record; before the first one it
    is that of the session's build, as long as its folder still holds what the session was started with"""
    kept = s.get(SESSION_FIELD)
    if isinstance(kept, dict):
        return kept
    now = s.get("app") or {}
    found = staged(now.get("dir"), now.get("app_name"))
    if isinstance(found, dict) and found["receipt"] != now.get("receipt_sha256"):
        return (
            "the last relaunch was stopped, and what the services run from is not known"
        )
    return found


def prompted(fr: Path) -> bool:
    """whether a system prompt (a permission, for one) is on the screen or waits to be. It is DisplayHost's and not the app's, and
    nothing takes it away when the app that asked is replaced"""
    raw = FRU.read_guest_file(fr / "frostline-system-alert.json", 65536)
    if not raw:
        return False
    try:
        return json.loads(raw).get("state") not in ("answered", "cancelled")
    except (ValueError, AttributeError):
        return True


def turned(host: Host, s: dict, fr: Path) -> bool:
    """whether this generation's screen was turned: DisplayHost goes on turning the touches after it replaced the app, so a tap
    lands elsewhere (measured: 10 of 10). `device rotate` leaves device-orientation; an app that turns itself, scene-orientation. The
    inner screen of a phone that folds lies on its side in it, so an app that stands so there was not turned"""
    if FRU.read_guest_file(fr / "device-orientation", 64):
        return True
    scene = FRU.read_guest_file(fr / "scene-orientation", 64).split()
    return bool(scene) and scene[0] not in (
        b"1",
        b"%d" % host.interface_for(s, 1),
    )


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


def changed(was: dict[str, str] | str, new: dict[str, str] | str) -> str | None:
    """what differs between two builds that a device's services are set up from, or None"""
    if isinstance(was, str) or isinstance(new, str):
        return was if isinstance(was, str) else str(new)
    if was.get("bundle") != new["bundle"]:
        return f"another bundle id ({was.get('bundle')} -> {new['bundle']})"
    return next((said for k, said in PARTS.items() if was.get(k) != new[k]), None)


def info_files(root: Path) -> dict[str, str]:
    """Info.plist and its translations with their digests: the app's name and the text of a permission prompt come from them"""
    return digests(
        root,
        chain(
            [root / "Info.plist", root / "InfoPlist.loctable"],
            root.glob("*.lproj/InfoPlist.strings"),
        ),
    )


def extension_files(root: Path) -> dict[str, str]:
    """every file of the app's extensions with its digest"""
    return digests(
        root, (f for folder in EXTENSIONS for f in (root / folder).rglob("*"))
    )


def digests(root: Path, files: Iterable[Path]) -> dict[str, str]:
    """the FILES that exist below ROOT, each with its digest (a link: where it points)"""
    found = {}
    for f in files:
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
    import frostline_test as FT  # looks for an installed kit when it loads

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
