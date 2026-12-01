"""The run policy: what a token may run and reach. Verb and device permissions, and the token's own area, quota,
app count, CLI children and run records. The Code Mode broker applies it; the HTTP front applies the same rules."""

import fcntl
import hashlib
import json
import os
import re
import secrets
import signal
import stat
import subprocess
import threading
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path
from typing import IO, Any, Literal, Self

DEVICE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z-]{0,39}$")
SCOPES = ("drive", "install", "admin")

# ------------------------------------------------------------------------------------------------------------ the verb table
# Kinds: F flag; N a finite number; N2 two numbers; W a word (no '/', no NUL; letters, digits and . _ : , @ + % = # ( ) - space);
# T free text (never a path the CLI opens); A an app (an added app's name, owner/name, or a path in the area); PI a path in the
# token's area (or an app bundle its own flb built); PO an output path in the area; PO- the same, or '-' (stdout).
# T+ text that may be given more than once (action='append'); COND a `wait --for` condition (first-ui | ready | device-gone |
# cache-ready | background-idle, or run-done RUN, or file PI); RUN a run record name (last or a name): the run must be one of
# the call's own device (checked against the run's record in the core's store through the CLI before the call, then pinned by name).
_DRIVE_WAIT = {"--timeout": "N"}
# lab 5 r5 (#685): every action can say what must happen after it
EXPECT_ACTIONS = (
    "tap",
    "swipe",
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
            "--count": "N",
            "--gap": "N",
            "--text": "T",
            "--contains": "F",
            "--nth": "N",
            "--wait": "N",
            "--ocr-only": "F",
        },
    ),
    "swipe": (
        "drive",
        ["N", "N", "N", "N", "N"],
        {"--duration": "N", "--ease": "W", "--hold": "W", "--after": "W"},
    ),
    "pinch": ("drive", ["N", "N", "N", "N"], {"--distance": "N", "--angle": "N"}),
    "multitouch": ("drive", ["PI"], {}),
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
    # an agent session claims its own fresh device (a-ID) so its first forward is armed for it: needs a session id, takes no option
    "claim": ("drive", ["W"], {}),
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
            "--raw": "F",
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
    # a member's own device, as the CLI's `flow`, `net probe` and `autopsy` are (Code Mode d.test.flow, d.net.probe, d.autopsy)
    "flow": ("drive", ["PI"], {"--output": "PO", "--strict": "F"}),
    "net": (
        "drive",
        ["W", "T"],
        {"--method": "W", "--contains": "T", "--timeout": "N"},
    ),
    "autopsy": ("drive", [], {"--run": "RUN"}),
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
    "swipe",
    "key",
    "type",
    "tap-label",
    "back",
)
for _v in SETTLE_ACTIONS:
    VERBS[_v][2].update({"--no-wait": "F", "--settle-timeout": "W", "--strict": "F"})
    VERBS[_v][2].update({"--settle": "F"} if _v != "back" else {})
VERBS["swipe"][2].update({"--curve": "W", "--no-kick": "F"})
VERBS["wait-stable"][2].update({"--whole": "F"})
VERBS["ui-tree"][2].update({"--text": "F"})  # #712
# logs of a run record (#695): --run RUN, or --service / --launcher, which read the device's last run (pinned by serve)
VERBS["logs"][2].update(
    {"--run": "RUN", "--service": "W", "--launcher": "F", "--all": "F"}
)
WORD = re.compile(r"^[A-Za-z0-9._:,@+%=#() -]{1,200}$")
APPNAME = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}(/[A-Za-z0-9][A-Za-z0-9_.-]{0,63})?$"
)
RUNNAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")


class Refused(Exception):
    def __init__(
        self, status: int, error: str, message: str, next_step: str | None = None
    ) -> None:
        super().__init__(message)
        self.status, self.error, self.message = status, error, message
        self.next = next_step


def scope_refusal(rec: dict[str, Any], what: str, allowed: tuple[str, ...]) -> Refused:
    """The refusal of a call the token's scopes do not cover: what is needed, what the token holds, and the one command
    that would let it through (a member mints their own tokens on their serve; a token cannot raise itself)."""
    held = sorted(scopes_of(rec))
    return Refused(
        403,
        "scope",
        "{} requires {} permission. This token holds {}.".format(
            what, " or ".join(allowed), ", ".join(held) or "no scopes"
        ),
        "mint a token with the {} scope yourself on the box, outside this token: frostline serve token create --name NAME --scope {}".format(
            allowed[0], ",".join(held + [allowed[0]])
        ),
    )


def scopes_of(rec: dict[str, Any]) -> set[str]:
    return set(rec.get("scopes") or [])


def is_admin(rec: dict[str, Any]) -> bool:
    return "admin" in scopes_of(rec)


TOKEN_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
TOKEN_HASH = re.compile(r"[a-f0-9]{64}")


def delegated(rec: dict[str, Any]) -> bool:
    """a token acting for someone else: anything but an administrator with no device pin (the member's own session)"""
    return not is_admin(rec) or bool(rec.get("devices"))


def has_identity(rec: dict[str, Any]) -> bool:
    """the token's name and credential id, as the front sends them"""
    name, digest = rec.get("name"), rec.get("hash")
    return (
        isinstance(name, str)
        and isinstance(digest, str)
        and TOKEN_NAME.fullmatch(name) is not None
        and TOKEN_HASH.fullmatch(digest) is not None
    )


def require_identity(rec: dict[str, Any] | None) -> None:
    """Refuse a delegated authority that has no valid name and id (REVIEW-goru-jail finding 1): it would otherwise fall back to
    the member's own Code Mode files and have no quota or disk floor. No authority at all, and an unpinned administrator, pass."""
    if rec is not None and delegated(rec) and not has_identity(rec):
        raise Refused(
            403, "permission", "a delegated token must come with its name and id"
        )


MCP_AUTH_ENV = "FROSTLINE_MCP_RUN_AUTH"
# set by serve for a laptop's piped `frostline mcp`, and so for every process of that session
PIPE_ENV = "FROSTLINE_SERVE_PIPE"


def piped_flow_refusal(text: str) -> str | None:
    """Why a flow may not run in a piped session, or None. Only a check's own text reaches the box, so a `runFlow:` or
    `retry:` file could name nothing but a file already on the box, and the flow engine opens it wherever it points.
    Inline `commands:` stay. The flow is read with the engine's own YAML loader, so both see the same document."""
    import yaml  # ty: ignore

    try:
        pending: list[object] = list(yaml.load_all(text, Loader=yaml.SafeLoader))
    except (yaml.YAMLError, ValueError, OverflowError, RecursionError):
        return "the flow is not readable YAML"
    seen: set[int] = set()  # aliases share nodes, and may form a cycle
    while pending:
        node = pending.pop()
        if not isinstance(node, (dict, list, tuple)) or id(node) in seen:
            continue
        seen.add(id(node))
        if not isinstance(node, dict):
            pending.extend(node)
            continue
        for command in ("runFlow", "retry"):
            argument = node.get(command, {})
            if not isinstance(argument, dict) or "file" in argument:
                return (
                    f"{command} cannot open a file through a remote `frostline mcp`: only this check's text is on the box. "
                    f"Use {command}: {{commands: [...]}}"
                )
        pending.extend(node.keys())
        pending.extend(node.values())
    return None


def require_verb_scope(
    rec: dict[str, Any], verb: str
) -> tuple[str | tuple[str, ...], list[str], dict[str, str]] | None:
    spec = VERBS.get(verb)
    required = spec[0] if spec else "admin"
    allowed = required if isinstance(required, tuple) else (required,)
    if not is_admin(rec) and not scopes_of(rec).intersection(allowed):
        raise scope_refusal(rec, verb, allowed)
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
    if ("name" in rec or "hash" in rec or delegated(rec)) and not has_identity(rec):
        # a delegated token (not an unpinned administrator) is nothing without its name and credential id: they key its area,
        # its quota and its app list. REVIEW-goru-jail finding 1: never run it on the member's own files instead.
        raise ValueError(
            "invalid MCP artifact authority"
            if "name" in rec or "hash" in rec
            else "a delegated token must come with its name and id"
        )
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


# ---------------------------------------------------------------------- token areas, quota, app counts, runs, CLI children
# Moved from the Python serve unchanged apart from type annotations, f-strings and run_cli's `admit` hook. The formatter
# stays off so the layout matches the source it came from.
# fmt: off
CONF = Path(os.environ.get('FROSTLINE_SERVE_HOME') or Path.home() / '.config' / 'frostline-serve')
SPOOL = Path(os.environ.get('FROSTLINE_SERVE_SPOOL') or Path.home() / '.local' / 'share' / 'frostline-serve' / 'spool')
AREA_QUOTA = int(os.environ.get('FROSTLINE_SERVE_SPOOL_GB', '20')) << 30   # per token: uploads, trees and outputs together
MIN_FREE = 10 << 30                                                          # never fill the box's disk below this
MAX_CHILDREN = 4           # concurrent CLI calls per token
MAX_OUTPUT = 64 << 20
ADD_MAX = int(os.environ.get('FROSTLINE_SERVE_ADD_MAX', '20'))   # review 3 T2: app-store copies a token may make
RES_LOCK = threading.Lock()
RES: dict[str, dict[str, set[Any]]] = {}   # token hash -> {'children': set(Popen), 'socks': set(socket)}


def area_name(rec: dict[str, Any]) -> str:
    """the folder of a token's own area: its name and the first 12 hex digits of its credential id, as the broker's own token
    state is named. A token revoked and made again under the same name has another id, so it starts empty (REVIEW-goru-jail 1)."""
    if not has_identity(rec):
        raise Refused(403, "permission", "a token area needs the token's name and id")
    return f"{rec['name']}-{rec['hash'][:12]}"


def area(rec: dict[str, Any]) -> Path:
    """the token's own spool area (700)"""
    d = SPOOL / area_name(rec)
    SPOOL.mkdir(parents=True, mode=0o700, exist_ok=True)
    d.mkdir(mode=0o700, exist_ok=True)
    os.chmod(SPOOL, 0o700)
    os.chmod(d, 0o700)
    return d


INODE_COST = 4096   # review 3 L2: an empty file or folder costs this much of the quota


def area_bytes(d: str | Path) -> int:
    n = 0
    for r, ds, fs in os.walk(d):
        n += INODE_COST * len(ds)
        for f in fs:
            try:
                n += os.lstat(os.path.join(r, f)).st_size + INODE_COST
            except OSError:
                pass
    return n


_ROOM_LOCK = threading.Lock()


@contextmanager
def room_ledger() -> Generator[dict[str, Any]]:
    """Serialize reservation changes across the HTTP daemon and its MCP children."""
    CONF.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = CONF / 'space-reservations.json'
    fd = os.open(CONF / '.space-reservations.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as source:
                if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                    raise ValueError('invalid ledger')
                data = source.read((1 << 20) + 1)
            if len(data) > 1 << 20:
                raise ValueError('large ledger')
            entries = json.loads(data)
            if not isinstance(entries, dict):
                raise ValueError('invalid ledger')
            entries = {key: row for key, row in entries.items()
                       if row.get('birth') and process_birth(row['pid']) == row['birth']}
        except FileNotFoundError:
            entries = {}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            raise Refused(507, 'space', 'the shared disk reservation ledger is unavailable') from None
        yield entries
        tmp = CONF / f'.space-{secrets.token_hex(8)}'
        try:
            out = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
            with os.fdopen(out, 'w') as target:
                json.dump(entries, target, separators=(',', ':'))
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
    finally:
        os.close(fd)


def process_birth(pid: object) -> str | None:
    if type(pid) is not int or pid <= 0:
        return None
    try:
        return Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()[19]
    except (OSError, IndexError):
        return None


class room:
    """reserve N bytes of the token's own quota (and of the disk above MIN_FREE) for one request; 507 when they are not there.
    A context manager: the reservation ends with the request (what was written then counts in area_bytes).
    - floor=False only for verbs that write nothing (serve's NOFLOOR): cleanup works on a full disk, writers do not (review 4 F1).
    - The area is walked once, when the request starts, outside any lock; the figure is kept here (review 4 F3: each upload
      receive walked the whole area under the global lock).
    - An up-front reservation (outputs, add/push-file sources) also counts against the disk floor for every token while it is
      held (review 4 F4); an upload's reservation grows in 1 MiB steps as the bytes arrive (`more`), against the token's own
      quota, and does not block other tokens (review 3 T3)."""
    def __init__(self, rec: dict[str, Any], n: int, floor: bool = True, upfront: bool = True) -> None:
        self.name, self.n, self.a, self.floor, self.upfront = token_id(rec), 0, area(rec), floor, upfront
        self.base = area_bytes(self.a)
        self.key = secrets.token_hex(16)
        self.more(n, initial=True)

    def more(self, n: int, initial: bool = False) -> None:
        if n <= 0 and not (initial and self.floor):
            return
        with _ROOM_LOCK:
            with room_ledger() as ledger:
                st = os.statvfs(self.a)
                held = sum(row['n'] for row in ledger.values() if row['upfront']) if self.upfront else 0
                if self.floor and st.f_bavail * st.f_frsize - held - n < MIN_FREE:
                    raise Refused(507, 'space', 'the box disk is full (below its free-space floor)')
                reserved = sum(row['n'] for row in ledger.values() if row['name'] == self.name)
                if self.base + reserved + n > AREA_QUOTA:
                    raise Refused(507, 'space', 'your area quota is full')
                if n:
                    pid = os.getpid()
                    birth = process_birth(pid)
                    if birth is None:
                        raise Refused(507, 'space', 'the reservation owner could not be verified')
                    ledger[self.key] = {'pid': pid, 'birth': birth, 'n': self.n + n,
                                        'name': self.name, 'upfront': self.upfront}
            self.n += n

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *a: object) -> None:
        if not self.n:
            return
        with _ROOM_LOCK, room_ledger() as ledger:
            ledger.pop(self.key, None)


def source_bytes(rec: dict[str, Any], argv: list[str]) -> int:
    """review 4 F1: add and push-file copy their source out of the area (app store, app container): reserve its size"""
    if argv[0] not in ('add', 'push-file'):
        return 0
    src = next((x for x in argv[1:] if x.startswith('/')), None)
    if not src:
        return 0
    try:
        if os.path.isdir(src):
            return area_bytes(src)
        return os.path.getsize(src)
    except OSError:
        return 0


def token_id(rec: dict[str, Any]) -> str:
    """a fixed-length id for a token's names in shared folders (16 hex digits: no name can be a prefix of another's). It covers the
    credential id too: a token made again under the same name does not inherit the old one's app list"""
    if not has_identity(rec):
        raise Refused(403, "permission", "a token needs its name and id")
    return 't' + hashlib.sha256(f"{rec['name']}\0{rec['hash']}".encode()).hexdigest()[:16]


_APPS_LOCK = threading.Lock()


def _apps_file(rec: dict[str, Any]) -> Path:
    """review 4 F2: the token's live apps, kept under CONF (the token cannot write there), not in its area"""
    d = CONF / 'apps'
    d.mkdir(parents=True, mode=0o700, exist_ok=True)
    return d / (token_id(rec) + '.json')


def _apps(rec: dict[str, Any]) -> list[str] | None:
    """the token's live app names; None when the list cannot be read (then the token counts as full)"""
    f = _apps_file(rec)
    if not f.exists():
        return []
    try:
        lst = json.loads(f.read_text())
        return lst if isinstance(lst, list) and all(isinstance(x, str) for x in lst) else None
    except (OSError, ValueError):
        return None


def _save_apps(rec: dict[str, Any], lst: list[str]) -> None:
    f = _apps_file(rec)
    tmp = f.with_name(f'.{f.name}.{secrets.token_hex(4)}')
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as fo:
        json.dump(lst, fo)
    os.replace(tmp, f)


def app_name(argv: list[str]) -> str | None:
    """the name an add / remove acts on (scoped add needs --name: review 4 F2), without an owner/ prefix"""
    if argv[0] == 'add':
        n = next((x.split('=', 1)[1] for x in argv if x.startswith('--name=')), None)
    else:
        n = next((x for x in argv[1:] if not x.startswith('-')), None)
    return n.split('/')[-1] if n else None


def add_allowed(rec: dict[str, Any], argv: list[str]) -> None:
    """review 3 T2 / review 4 F2: each add copies the app into the box's app store, outside the area: at most ADD_MAX live
    apps per token. A name already listed (a replace) is free; any other add needs room; remove takes the name off"""
    name = app_name(argv)
    if not name:
        raise Refused(400, 'usage', 'add needs --name NAME for this token (the app count is kept by name)')
    with _APPS_LOCK:
        lst = _apps(rec)
        if lst is None:
            raise Refused(507, 'space', 'this token\'s app list cannot be read: ask the box admin')
        if name not in lst and len(lst) >= ADD_MAX:
            raise Refused(507, 'space', f'this token has {len(lst)} apps (the most it may): remove one first')


def note_app(rec: dict[str, Any], argv: list[str], ok: bool) -> None:
    """after a successful add or remove: keep the live list"""
    if not ok:
        return
    name = app_name(argv)
    if not name:
        return
    with _APPS_LOCK:
        lst = _apps(rec)
        if lst is None:
            return
        if argv[0] == 'add' and name not in lst:
            lst.append(name)
        elif argv[0] == 'remove' and name in lst:
            lst.remove(name)
        _save_apps(rec, lst)


def _same_device(a: object, b: object) -> bool:
    return (a or None) == (b or None)


def run_device(path: object) -> str | None | Literal[False]:
    """the device a run record was made on (the 'device' of the run's own copy of its session record, which the core keeps in its
    store; the default device has none), or False when the record cannot be read (then it is nobody's: fail closed)"""
    import frostline_sessions as SS

    try:
        if not isinstance(path, str) or not path.startswith('/'):
            return False
        s = SS.run_session(Path(path).name)
        return s.get('device') if isinstance(s, dict) else False
    except (OSError, ValueError):
        return False


def run_names(argv: list[str]) -> tuple[list[int], bool]:
    """the indexes in ARGV of run names a scoped call reads (run show NAME, logs --run=NAME, wait --for run-done NAME), and
    whether the call reads the device's last run without naming it (run show, logs --service/--launcher)"""
    at: list[int] = []
    implicit = False
    if argv[0] == 'run' and len(argv) > 1 and 'show' in argv:
        k = argv.index('show')
        if k + 1 < len(argv) and not argv[k + 1].startswith('-'):
            at.append(k + 1)
        else:
            implicit = True
    if argv[0] == 'logs':
        k = next((j for j, x in enumerate(argv) if x.startswith('--run=')), None)
        if k is not None:
            at.append(k)
        elif any(x.startswith('--service=') or x == '--launcher' for x in argv):
            implicit = True
    if argv[0] == 'wait' and '--for' in argv:
        k = argv.index('--for')
        if argv[k + 1:k + 2] == ['run-done']:
            at.append(k + 2)
    return at, implicit


def resolve_run(rec: dict[str, Any], device: str | None, name: str, cwd: str | Path) -> str:
    """the run NAME means for this call (through the CLI: `run show NAME --json` on the call's device), refused unless it was
    made on that device. -> the run's own name (pinned: a later `up` cannot change what the call reads)"""
    cmd = ['frostline'] + (['--device', device] if device else []) + ['run', 'show', name, '--json']
    rc, out, _ = run_cli(rec, cmd, None, 60, cwd)
    try:
        r = json.loads(out.decode(errors='replace').strip().split('\n')[-1])
    except (ValueError, IndexError):
        r = None
    if rc != 0 or not isinstance(r, dict) or not r.get('ok'):
        raise Refused(404, 'not-found', f'no run {name[:80]} on this device (frostline run list)')
    dev = run_device(r.get('path'))
    got = os.path.basename(str(r.get('path') or '').rstrip('/'))
    if dev is False or not _same_device(dev, device) or not RUNNAME.fullmatch(got or '-'):
        raise Refused(403, 'run', f'run {name[:80]} is not one of this device\'s runs')
    return got


def own_runs(rec: dict[str, Any], device: str | None, argv: list[str],
             cwd: str | Path) -> tuple[list[str], str | None]:
    """scoped calls read only runs made on their own device (pinned: the token's device; else the device field). A named or
    implicit run (last, --service, --launcher) is resolved and checked, then passed by name. -> (argv, the resolved name)"""
    if is_admin(rec) or not argv:
        return argv, None
    at, implicit = run_names(argv)
    got = None
    for k in at:
        v = argv[k].split('=', 1)[1] if argv[k].startswith('--run=') else argv[k]
        got = resolve_run(rec, device, v, cwd)
        argv[k] = '--run=' + got if argv[k].startswith('--run=') else got
    if implicit:
        got = resolve_run(rec, device, 'last', cwd)
        if argv[0] == 'run':
            argv.insert(argv.index('show') + 1, got)
        else:
            argv.append('--run=' + got)
    return argv, got


def last_json(out: bytes) -> tuple[list[str], Any]:
    lines = out.decode(errors='replace').rstrip('\n').split('\n')
    return lines, json.loads(lines[-1])


def only_my_ps(out: bytes, devs: list[str]) -> bytes:
    """`ps` for a pinned token: its own devices, no other device's leftovers, not the box's live count"""
    try:
        lines, r = last_json(out)
        rows = [d for d in r.get('devices') or [] if isinstance(d, dict) and d.get('device') in devs]
        r = {'ok': r.get('ok', True), 'devices': rows, 'live': len(rows), 'leftover': [], 'clean': True}
        if rows:
            r['next'] = 'frostline down   (each of your devices; --all is the box admin\'s)'
        lines[-1] = json.dumps(r)
        return '\n'.join(lines).encode()
    except (ValueError, IndexError, AttributeError):
        return json.dumps({'ok': False, 'error': 'filtered', 'message': 'ps not readable'}).encode()


def only_my_runs(out: bytes, device: str | None, limit: int) -> bytes:
    """`run list` for a scoped token: the runs made on the call's device, at most LIMIT"""
    try:
        lines, r = last_json(out)
        rows = [x for x in r.get('runs') or [] if isinstance(x, dict) and _same_device(run_device(x.get('path')), device)
                and run_device(x.get('path')) is not False][:limit]
        r = {'ok': r.get('ok', True), 'runs': rows, 'count': len(rows), 'next': 'frostline run show NAME'}
        lines[-1] = json.dumps(r)
        return '\n'.join(lines).encode()
    except (ValueError, IndexError, AttributeError):
        return json.dumps({'ok': False, 'error': 'filtered', 'message': 'run list not readable'}).encode()


RUN_LIST_SCAN = 200   # a scoped run list asks the CLI for this many, then keeps the device's own


def list_limit(rec: dict[str, Any], argv: list[str]) -> int | None:
    """a scoped run list: ask the CLI for RUN_LIST_SCAN rows (others' are dropped after), keep the caller's --limit"""
    if is_admin(rec) or not argv or argv[0] != 'run' or 'list' not in argv:
        return None
    want = 20
    for j, x in enumerate(argv):
        if x.startswith('--limit='):
            want = max(1, min(200, int(float(x.split('=', 1)[1]))))
            argv[j] = f'--limit={RUN_LIST_SCAN}'
            break
    else:
        argv.insert(1, f'--limit={RUN_LIST_SCAN}')
    return want


def filter_output(rec: dict[str, Any], argv: list[str], device: str | None, out: bytes, want: int | None = None) -> bytes:
    """what a scoped token may read of a call's answer (review 2 N12 for devices; ps and run list the same way)"""
    if is_admin(rec) or not argv:
        return out
    if argv[0] == 'devices' and rec.get('devices'):
        return only_my_devices(out, rec['devices'])
    if argv[0] == 'ps' and rec.get('devices'):
        return only_my_ps(out, rec['devices'])
    if argv[0] == 'run' and 'list' in argv:
        return only_my_runs(out, device, want or 20)
    return out


def only_my_devices(out: bytes, devs: list[str]) -> bytes:
    """`devices` for a pinned token lists its own devices only"""
    lines = out.decode(errors='replace').rstrip('\n').split('\n')
    try:
        r = json.loads(lines[-1])
        if isinstance(r.get('types'), list):
            return out
        r = {'ok': r.get('ok', True), 'devices': [d for d in r.get('devices') or [] if isinstance(d, dict) and d.get('device') in devs]}
        lines[-1] = json.dumps(r)   # review 3 L4: not the box's live count or CPU set either
        return '\n'.join(lines).encode()
    except (ValueError, IndexError, AttributeError):
        return json.dumps({'ok': False, 'error': 'filtered', 'message': 'device list not readable'}).encode()


def run_cli(rec: dict[str, Any], cmd: list[str], stdin: bytes | None, timeout: float, cwd: str | Path, *,
            admit: Callable[[], None] | None = None, connected: Callable[[], bool] | None = None,
            env: dict[str, str] | None = None) -> tuple[int, bytes, bytes]:
    """one CLI call as a registered child of the token (killed if the token is revoked); at most MAX_CHILDREN at once.
    `admit` runs under the registry lock before the child starts and raises to refuse it"""
    with RES_LOCK:
        if admit is not None:
            admit()
        r = RES.setdefault(rec['hash'], {'children': set(), 'socks': set()})
        if len(r['children']) >= MAX_CHILDREN:
            raise Refused(429, 'busy', f'at most {MAX_CHILDREN} calls at once per token')
        # review 3 L3: its own process group, so a revoke or a timeout ends the CLI's children too
        # Every CLI wrapper must carry the token origin through dispatch.
        child_env = dict(os.environ if env is None else env, FROSTLINE_SERVE_CHILD='1') if os.path.basename(cmd[0]) == 'frostline' else env
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, cwd=str(cwd), env=child_env, start_new_session=True)
        r['children'].add(p)
    bufs: dict[str, list[bytes]] = {'out': [], 'err': []}
    over: list[str] = []

    def pump(f: IO[bytes] | None, key: str, cap: int) -> None:
        assert f is not None
        n = 0
        while True:
            b = f.read(1 << 16)
            if not b:
                break
            n += len(b)
            if n > cap:   # review 3 L9: output held in memory is capped
                over.append(key)
                kill_group(p)
                break
            bufs[key].append(b)
    th = [threading.Thread(target=pump, args=(p.stdout, 'out', MAX_OUTPUT), daemon=True),
          threading.Thread(target=pump, args=(p.stderr, 'err', 1 << 20), daemon=True)]
    for x in th:
        x.start()
    try:
        if stdin is not None:
            assert p.stdin is not None
            try:
                p.stdin.write(stdin)
                p.stdin.close()
            except OSError:
                pass
        try:
            if connected is None:
                p.wait(timeout=timeout)
            else:
                deadline = time.monotonic() + timeout
                while p.poll() is None:
                    if not connected():
                        terminate_group(p)
                        raise Refused(499, 'cancelled', 'Client disconnected')
                    try:
                        p.wait(timeout=min(0.25, max(0, deadline - time.monotonic())))
                    except subprocess.TimeoutExpired:
                        if time.monotonic() >= deadline:
                            raise
            code = p.returncode
        except subprocess.TimeoutExpired:
            kill_group(p)
            code = 124
        for x in th:
            x.join(2)   # a grandchild holding the pipes does not keep the answer
        if over:
            return 125, b'', f'output larger than {MAX_OUTPUT} bytes: stopped'.encode()
        return code, b''.join(bufs['out']), (b''.join(bufs['err']) if code != 124 else b'timeout')
    finally:
        # (no group kill after a normal exit: background jobs a verb starts, such as a recorder, may share the group)
        with RES_LOCK:
            r['children'].discard(p)


def terminate_group(p: subprocess.Popen[bytes]) -> None:
    try:
        os.killpg(p.pid, signal.SIGTERM)
        p.wait(timeout=3)
    except PermissionError:
        # A sudo monitor cannot be signalled by Serve. Its stdin owner must send EOF.
        pass
    except subprocess.TimeoutExpired:
        kill_group(p)
    except ProcessLookupError:
        pass
    try:
        p.wait(timeout=3)
    except subprocess.TimeoutExpired:
        pass


def kill_group(p: subprocess.Popen[bytes]) -> None:
    """end a CLI call's whole process group (its own children too): on timeout, revoke and output overflow"""
    try:
        os.killpg(p.pid, 9)
    except OSError:
        pass
    try:
        p.kill()
    except OSError:
        pass
# fmt: on
