"""Shared verb and device permissions for the HTTP CLI and code-mode broker."""

import json
import re
from typing import Any

DEVICE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z-]{0,39}$")
SCOPES = ("drive", "install", "admin")

# ------------------------------------------------------------------------------------------------------------ the verb table
# Kinds: F flag; N a finite number; N2 two numbers; W a word (no '/', no NUL; letters, digits and . _ : , @ + % = # ( ) - space);
# T free text (never a path the CLI opens); A an app (an added app's name, owner/name, or a path in the area); PI a path in the
# token's area (or an app bundle its own flb built); PO an output path in the area; PO- the same, or '-' (stdout).
# T+ text that may be given more than once (action='append'); COND a `wait --for` condition (first-ui | ready | device-gone |
# cache-ready | background-idle, or run-done RUN, or file PI); RUN a run record name (last or a name): the run must be one of
# the call's own device (checked against RUN/session.json through the CLI before the call, then pinned by name).
_DRIVE_WAIT = {"--timeout": "N"}
# lab 5 r5 (#685): every action can say what must happen after it
EXPECT_ACTIONS = (
    "tap",
    "double-tap",
    "swipe",
    "hold",
    "key",
    "type",
    "tap-label",
    "back",
    "pinch",
)
_EXPECT_OPTS = {
    "--expect-visible": "T+",
    "--expect-gone": "T+",
    "--expect-change": "F",
    "--expect-navigated": "F",
    "--expect-contains": "F",
    "--expect-timeout": "W",
    "--step": "W",
}
WAIT_CONDS = {
    "first-ui": None,
    "ready": None,
    "device-gone": None,
    "cache-ready": None,
    "background-idle": None,
    "run-done": "RUN",
    "file": "PI",
}
VERBS = {
    "up": (
        "drive",
        ["A"],
        {
            "--name": "W",
            "--minutes": "N",
            "--timeout": "N",
            "--time-scale": "N",
            "--ui-timeout": "N",
            "--appearance": "W",
            "--language": "W",
            "--locale": "W",
            "--device-type": "W",
            "--status-bar-941": "F",
            "--status-bar-time": "W",
            "--auto-allow-alerts": "F",
            "--doctor": "F",
            "--clear-state": "F",
            "--keychain": "F",
            "--keep-keychain": "F",
            "--location": "W",
            "--dev": "F",
            "--no-wait": "F",
            "--app": "PI",
            "--app-arg": "T+",
        },
    ),
    # (review 2 N7: --secrets/--secret-env/--secret-arg set any environment variable of the app, DYLD_* included: admin only)
    "down": ("drive", [], dict(_DRIVE_WAIT, **{"--session": "W"})),
    "relaunch": (
        "drive",
        [],
        {
            "--timeout": "N",
            "--clear-state": "F",
            "--keychain": "F",
            "--keep-keychain": "F",
            "--app": "A",
            "--until": "W",
            "--app-only": "F",
        },
    ),
    "tap": (
        "drive",
        ["N", "N"],
        {
            "--hold": "N",
            "--text": "T",
            "--contains": "F",
            "--nth": "N",
            "--wait": "N",
            "--ocr-only": "F",
        },
    ),
    "double-tap": ("drive", ["N", "N"], {"--hold": "N", "--gap": "N"}),
    "swipe": ("drive", ["N", "N", "N", "N", "N"], {"--duration": "N", "--ease": "W"}),
    "pinch": ("drive", ["N", "N", "N", "N"], {"--distance": "N", "--angle": "N"}),
    "multitouch": ("drive", ["PI"], {}),
    "hold": (
        "drive",
        ["N", "N"],
        {"--ms": "W", "--to": "N2", "--move-ms": "W", "--after-ms": "W"},
    ),
    "type": (
        "drive",
        ["T"],
        {"--via": "W", "--no-verify": "F", "--secret": "F", "--no-check": "F"},
    ),
    "key": (
        "drive",
        ["W"],
        {
            "--count": "N",
            "--hold": "W",
            "--gap": "W",
            "--down": "F",
            "--up": "F",
            "--timeline": "W",
        },
    ),
    "back": ("drive", [], dict(_DRIVE_WAIT)),
    "snapshot": ("drive", [], dict(_DRIVE_WAIT)),
    "rotate": ("drive", ["W"], {"--wait": "N"}),
    "screenshot": ("drive", ["PO-"], {"--native": "F", "--scale": "W"}),
    "watch": (
        "drive",
        [],
        {
            "--element": "T",
            "--rect": "T",
            "--during": "PI",
            "--frames": "N:12",
            "--scale": "W",
        },
    ),
    "record": (
        "drive",
        ["PO"],
        {
            "--seconds": "N:600",
            "--background": "F",
            "--stop": "F",
            "--region": "W",
            "--element": "T",
            "--rect": "T",
            "--scale": "W",
            "--video": "F",
            "--no-audio": "F",
            "--raw": "F",
            "--max-mb": "N:2048",
            "--slowmo": "N:1000",
            "--strip": "F",
            "--strip-every": "N",
            "--strip-count": "N:200",
            "--motion": "F",
        },
    ),
    "ui-tree": ("drive", [], {"--all": "F", "--compact": "F", "--diff": "F"}),
    "find": (
        "drive",
        ["T"],
        {
            "--contains": "F",
            "--index": "N",
            "--wait": "N",
            "--hold": "N",
            "--no-settle": "F",
            "--drawn": "F",
        },
    ),
    "tap-label": (
        "drive",
        ["T"],
        {
            "--contains": "F",
            "--index": "N",
            "--wait": "N",
            "--hold": "N",
            "--no-settle": "F",
            "--drawn": "F",
        },
    ),
    "wait-for": (
        "drive",
        ["T"],
        {
            "--gone": "F",
            "--contains": "F",
            "--timeout": "N",
            "--fail-if": "T+",
            "--ignore-alerts": "F",
            "--appear-within": "N",
            "--still-for": "N",
            "--new": "F",
            "--include-typed": "F",
        },
    ),
    "wait-stable": ("drive", ["N"], {"--timeout": "N"}),
    "ocr": ("drive", [], {"--text": "T", "--contains": "F"}),
    "status": ("drive", [], {}),
    "devices": ("drive", ["W"], {}),
    "logs": (
        "drive",
        [],
        {
            "--since": "N",
            "--cursor": "N",
            "--tail": "N",
            "--grep": "T",
            "--level": "W",
            "--js": "F",
            "--native": "F",
            "--app-stdout": "F",
        },
    ),
    "motion": (
        "drive",
        ["W", "PO"],
        {
            "--element": "W",
            "--channel": "W",
            "--plot": "PO",
            "--every": "N",
            "--fields": "W",
            "--top": "N",
            "--target-fps": "N",
            "--layers": "W",
            "--frames": "W",
            "--mb": "N:2048",
            "--max-mb": "N:2048",
        },
    ),
    "strip": (
        "drive",
        ["PI"],
        {
            "--out": "PO",
            "--name": "W",
            "--every": "N",
            "--count": "N:200",
            "--from": "N",
            "--to": "N",
            "--cols": "N:50",
            "--crop": "W",
            "--element": "W",
            "--motion": "PI",
        },
    ),
    # review 2 N1: no --run / run positional: a session id names any device's run (screenshots, logs); the default is the
    # forced device's last session
    "report": ("drive", [], {"--out": "PO", "--max-mb": "N:200", "--shots": "N:50"}),
    "doctor": (
        "drive",
        [],
        {"--last": "F", "--bisect": "F", "--max-launches": "N", "--out": "PO"},
    ),
    "audio": (
        "drive",
        [],
        {"--out": "PO", "--fps": "N", "--window": "N", "--per-window": "F"},
    ),
    "apps": (("drive", "install"), [], {}),
    "version": (("drive", "install"), [], {}),
    "add": (
        "install",
        ["PI"],
        {
            "--name": "W",
            "--no-warm": "F",
            "--replace": "F",
            "--resources-only": "F",
        },
    ),
    "remove": ("install", ["A"], {}),
    "push-file": ("install", ["A", "PI", "T"], {"--to": "W"}),
    "data": (
        "install",
        ["W", "A"],
        {"--all": "F", "--keychain": "F", "--keep-keychain": "F"},
    ),
    # tooling verbs of 11-17/18 (#695 #697 #700 #701 #714, lab 5 #685). Admin only, by being absent: gc (#711: removes run
    # records of every device), down --all / --wait (#700: every device of the account), capture (#706: runs flow files,
    # whose takeScreenshot / startRecording paths and runFlow files serve cannot confine), flow and test as before.
    "ps": ("drive", [], {}),  # output: the token's own devices only (pinned)
    "look": (
        "drive",
        [],
        {
            "--image": "F",
            "--inline-png": "F",
            "--zoom": "T",
            "--labels": "N:200",
            "--all-labels": "F",
            "--only": "W",
        },
    ),
    "stats": ("drive", [], {"--seconds": "N:600"}),
    "wait": ("drive", [], {"--for": "COND", "--timeout": "N"}),
    "expect": (
        "drive",
        [],
        {
            "--visible": "T+",
            "--gone": "T+",
            "--change": "F",
            "--navigated": "F",
            "--contains": "F",
            "--timeout": "W",
            "--step": "W",
        },
    ),
    "run": (
        "drive",
        ["W", "RUN"],
        {"--limit": "N:200", "--all": "F"},
    ),  # show [RUN] | list; list output: own device's runs
    "open-url": ("drive", ["T"], {"--inline-png": "F"}),
    "posture": ("drive", ["W"], {"--wait": "N:600"}),
    "appearance": (
        "drive",
        ["W"],
        {"--wait": "N:600"},
    ),  # light | dark on the live device (lab 2 t134, dd4bc5b5)
}
for _v in EXPECT_ACTIONS:
    VERBS[_v][2].update(_EXPECT_OPTS)
# lab 5 r6 (#703): input verbs wait for changed-then-still; and the small options of the same train
SETTLE_ACTIONS = (
    "tap",
    "double-tap",
    "swipe",
    "hold",
    "key",
    "type",
    "tap-label",
    "back",
)
for _v in SETTLE_ACTIONS:
    VERBS[_v][2].update({"--no-wait": "F", "--settle-timeout": "W", "--strict": "F"})
VERBS["swipe"][2].update({"--curve": "W", "--no-kick": "F"})
VERBS["wait-stable"][2].update({"--whole": "F"})
VERBS["up"][2].update({"--framestats": "F"})  # #714
VERBS["ui-tree"][2].update({"--text": "F"})  # #712
# logs of a run record (#695): --run RUN, or --service / --launcher, which read the device's last run (pinned by serve)
VERBS["logs"][2].update(
    {"--run": "RUN", "--service": "W", "--launcher": "F", "--all": "F"}
)
GLOBAL_FLAGS = {"--json"}
WORD = re.compile(r"^[A-Za-z0-9._:,@+%=#() -]{1,200}$")
APPNAME = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}(/[A-Za-z0-9][A-Za-z0-9_.-]{0,63})?$"
)
RUNNAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")


class Refused(Exception):
    def __init__(self, status: int, error: str, message: str) -> None:
        super().__init__(message)
        self.status, self.error, self.message = status, error, message


def scopes_of(rec: dict[str, Any]) -> set[str]:
    return set(rec.get("scopes") or [])


def is_admin(rec: dict[str, Any]) -> bool:
    return "admin" in scopes_of(rec)


MCP_AUTH_ENV = "FROSTLINE_MCP_RUN_AUTH"


def require_verb_scope(
    rec: dict[str, Any], verb: str
) -> tuple[str | tuple[str, ...], list[str], dict[str, str]] | None:
    spec = VERBS.get(verb)
    required = spec[0] if spec else "admin"
    allowed = required if isinstance(required, tuple) else (required,)
    if not is_admin(rec) and not scopes_of(rec).intersection(allowed):
        raise Refused(
            403, "scope", "{} requires {} permission".format(verb, " or ".join(allowed))
        )
    return spec


def mcp_run_auth(raw: str, uid: int) -> dict[str, Any]:
    """Decode the policy from the authenticated daemon's private child environment."""
    rec = json.loads(raw)
    if (
        not isinstance(rec, dict)
        or type(rec.get("uid")) is not int
        or rec["uid"] != uid
        or not isinstance(rec.get("scopes"), list)
        or not rec["scopes"]
        or any(scope not in SCOPES for scope in rec["scopes"])
        or not isinstance(rec.get("devices"), list)
        or any(
            not isinstance(dev, str) or not DEVICE.fullmatch(dev)
            for dev in rec["devices"]
        )
    ):
        raise ValueError("invalid MCP execution authority")
    if ("name" in rec or "hash" in rec) and not (
        isinstance(rec.get("name"), str)
        and isinstance(rec.get("hash"), str)
        and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", rec["name"])
        and re.fullmatch(r"[a-f0-9]{64}", rec.get("hash", ""))
    ):
        raise ValueError("invalid MCP artifact authority")
    return rec


def authorize_code_call(
    rec: dict[str, Any], device: str | None, argv: list[str]
) -> None:
    if is_admin(rec):
        return
    if device_for(rec, device) != device:
        raise Refused(
            403, "scope", "the token needs permission for the selected device"
        )
    verb = argv[0]
    # Background take leases can outlive an individual output reservation.
    # The manifest separately permits quota-reserved foreground recording.
    if verb == "record":
        raise Refused(403, "scope", "record requires admin permission")
    if argv == ["forward", "ls"]:
        require_verb_scope(rec, "status")
    else:
        require_verb_scope(rec, verb)
    if "--" in argv and any(
        value.startswith("--") for value in argv[argv.index("--") + 1 :]
    ):
        raise Refused(
            403,
            "scope",
            f"{verb} cannot use flag-like positional text with scoped permission",
        )


def device_for(rec: dict[str, Any], device: str | None) -> str | None:
    """the device the call runs on: a pinned token's (forced; another is refused), else the device field (a name) or none"""
    if device is not None and (
        not isinstance(device, str) or not DEVICE.fullmatch(device)
    ):
        raise Refused(400, "usage", "device is a name")
    devs = rec.get("devices") or []
    if devs and not is_admin(rec):
        if device and device not in devs:
            raise Refused(403, "device", f"this token may not act on device {device}")
        if not device:
            if len(devs) > 1:
                raise Refused(
                    403,
                    "device",
                    "this token acts on {}: pass device".format(",".join(devs)),
                )
            device = devs[0]
    return device
