"""CLI parsing and live scene-region posture updates."""

import argparse
import json
import os
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

POSTURE_STATES = ("closed", "half", "open")


def posture_spec(state: str, screen: Sequence[float]) -> str:
    """lab 3 v189: the scene regions a posture grants (run.py scene_regions_entry uses the same rule)."""
    return f"division:{screen[0] / 2:g},0,0,{screen[1]:g}" if state == "half" else ""


def run(
    a: argparse.Namespace,
    live_frames: Callable[[], Path],
    fail: Callable[..., Exception],
) -> dict[str, object]:
    """lab 3 v189/v190 posture P3: change the running device's posture live. The device must have been started with --posture on an
    iOS 27.1+ runtime (the runner writes FRAMES/frostline-posture.json and DisplayHost watches FRAMES/scene-regions). DisplayHost
    sends the new scene regions as a settings update and writes FRAMES/scene-regions-status; this waits for it. The app reads them
    with UIView reservedRegions(kind:) (MEASURED 27.2, lab 3 v190). Only the regions change: the panel switch and the hinge HID
    event are not implemented (the status says so)."""
    state = a.state.lower()
    if state not in POSTURE_STATES:
        raise fail(
            "usage", "posture is closed, half or open", next="frostline posture half"
        )
    fr = live_frames()
    try:
        status = json.loads((fr / "frostline-posture.json").read_text())
    except (OSError, ValueError):
        status = None
    if not status or not status.get("enabled"):
        raise fail(
            "unsupported",
            "this device was not started with --posture on an iOS 27.1+ runtime (or FROSTLINE_SCENE_REGIONS_OFF=1)",
            next="frostline down, then frostline up APP --posture open",
        )
    spec = posture_spec(state, status.get("screen_pt") or (402, 874))
    readback = fr / "scene-regions-status"
    try:
        readback.unlink()
    except OSError:
        pass
    tmp = fr / ".scene-regions.tmp"
    tmp.write_text(spec + "\n")
    os.replace(tmp, fr / "scene-regions")
    deadline = time.time() + float(a.wait)
    got = None
    while time.time() < deadline:
        try:
            got = dict(kv.split("=", 1) for kv in readback.read_text().split())
            break
        except (OSError, ValueError):
            time.sleep(0.05)
    sent = int(got.get("sent", 0)) if got else 0
    out: dict[str, object] = {
        "ok": sent > 0,
        "posture": state,
        "regions": spec,
        "host": got,
        "panel_switch": False,
        "hinge_hid": False,
    }  # ok = sent
    if not out["ok"]:
        out["next"] = (
            f"frostline logs --grep scene-regions   (the host {'did not answer' if got is None else 'sent it to no scene'})"
        )
    else:
        status.update(posture=state, spec=spec)
        tmp = fr / ".frostline-posture.tmp"
        tmp.write_text(json.dumps(status, sort_keys=True) + "\n")
        os.replace(tmp, fr / "frostline-posture.json")
    return out


def add_display_parsers(
    sub: argparse._SubParsersAction,
    ex: Callable[..., dict[str, Any]],
    dur_syntax: Callable[[str], float | int | str],
) -> None:
    ro = sub.add_parser(
        "rotate",
        help="turn the device; the app's interface follows if the app supports it (lab 2 C170)",
        **ex(
            "frostline rotate landscape-left",
            "frostline rotate portrait",
            "frostline rotate 4   (UIDeviceOrientation)",
        ),
    )
    ro.add_argument(
        "orientation",
        help="portrait, landscape-left, landscape-right, upside-down, face-up, face-down, or 1..6",
    )
    ro.add_argument(
        "--wait",
        type=dur_syntax,
        default=3.0,
        help="app seconds to wait for the interface to turn (default 3)",
    )
    po = sub.add_parser(
        "posture",
        help="foldable posture of the running device (iOS 27.1+; started with up --posture): half grants the "
        "division scene region the app reads with reservedRegions(kind:); no panel switch yet",
        **ex("frostline posture half", "frostline posture open"),
    )
    po.add_argument("state", help="closed, half or open")
    po.add_argument(
        "--wait",
        type=float,
        default=3.0,
        help="wall seconds to wait for the host to send it (default 3)",
    )
    ap_ = sub.add_parser(
        "appearance",
        help="switch the running device to light or dark, like simctl ui appearance; it survives relaunch",
        **ex("frostline appearance dark", "frostline appearance light --wait 5"),
    )
    ap_.add_argument("style", help="light or dark")
    ap_.add_argument(
        "--wait",
        type=dur_syntax,
        default=3.0,
        help="app seconds to wait for the app to apply it and the screen to settle (default 3)",
    )
