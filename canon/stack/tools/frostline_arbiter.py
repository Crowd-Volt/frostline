"""frostline_arbiter.py: team mode as one root service (tenancy P3). These are operations of the namespace service
(frostline_nsd.py, which binds this module with bind() and serves its OPS table); canon/docs/ARBITER.md is the contract.

A team box is several ordinary accounts, each with its own core, state, serve and devices. The OS separates them. What they share is
scarce and decided here, by root, from what the kernel says about the peer (SO_PEERCRED, SO_PEERPIDFD), never from a message:

  membership   /etc/frostline/team.json (root's): who may use this box's devices, each one's serve port, device slots and forward
               address range, and who is an admin. No file = a personal box: no member check, no slot cap here.
  slots        a running device is a `spawn supervise`: the member's and the box's count are taken under one lock before the fork.
  listing      the slot table is the admin's read-only view of who runs what.
  members      `team.add|remove|set|enroll|ls`: root's operations (ls: an admin's too).
  forwards     frostline_fwlease.py: the lease the forward supervisor used to be.

Nothing here runs a program because a message names one: the programs are the kit's front and systemctl, with fixed arguments, run AS
the member with no capability.
"""

import contextlib
import fcntl
import grp
import json
import os
import pwd
import re
import select
import signal
import socket
import stat
import subprocess
import sys
import time
from collections.abc import Callable, Generator
from types import ModuleType
from typing import Any, Protocol

import frostline_nsproto as proto

REGISTRY = "/etc/frostline/team.json"
NAME_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
DEVICE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
MAX_REGISTRY = 64 << 10
OWNER = 0  # who must own the registry (root; the unit tests name themselves)
FIRST_PORT, LAST_PORT = 7401, 7499
MAX_MEMBERS = 99
NETS = 99  # forward address ranges 127.(100+net).*.*: net 0..98 (127.199 stays unused)
DEFAULT_BOX_SLOTS = 24
DEFAULT_MEMBER_SLOTS = 6
SLOTS_DIR = os.path.join(proto.RUN_DIR, "slots")
SLOT_LOCK = os.path.join(proto.RUN_DIR, "slots.lock")
TEAM_LOCK = os.path.join(proto.RUN_DIR, "team.lock")
CLEANUP_TIMER = "frostline-gc.timer"  # the daily cleanup of the member's own state; install.sh enables only its account's
MEMBER_UNITS = (
    CLEANUP_TIMER,
    "frostline-core.socket",
    "frostline-serve.service",
    "frostline-mcp-broker.socket",
    "frostline-forward-broker.socket",
)
PUBLIC_OPS_IN_TEAM_MODE = ("hello", "team.show")
# the operations only root may ask: they are served on the root socket (0600) and refused on the shared one (0666), where members ask their own
ROOT_OPS = frozenset(
    ("team.add", "team.remove", "team.set", "team.enroll", "team.sync")
)
INTERNAL_DEVICES = (
    "bgcache",
    "bgls",
)  # the runtime's own chores (the shared-cache build, the launch-services pass): listed, never a member's slot.
# The label is the member's own word, so a member can dodge its cap by it: slots are fairness, the user slice is the bound (ARBITER.md)


class PeerLike(Protocol):
    """What the arbiter reads of a connected peer (frostline_nsd.Peer): facts the kernel gave the service."""

    uid: int
    pid: int
    pidfd: int
    cgroup: str
    device: bool
    alone: bool

    def alive(self) -> bool: ...


N: Any = None  # the namespace service module (frostline_nsd), bound at start: it runs as __main__, so it cannot be imported back


def bind(nsd: ModuleType) -> None:
    global N
    N = nsd


def refused(why: str, code: str = "refused") -> Exception:
    return N.Refused(why, code)


# ---- the registry ---------------------------------------------------------------------------------------------------------------


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f"duplicate key {k!r}")
        out[k] = v
    return out


def validate(doc: object) -> dict[str, Any]:
    """The registry's shape, or ValueError naming the first defect."""
    if (
        not isinstance(doc, dict)
        or set(doc) != {"v", "box_slots", "members"}
        or doc["v"] != 1
    ):
        raise ValueError('team.json is {"v":1,"box_slots":N,"members":{...}}')
    box = doc["box_slots"]
    if type(box) is not int or not 0 <= box <= 4096:
        raise ValueError("box_slots must be a number from 0 to 4096")
    members = doc["members"]
    if not isinstance(members, dict) or len(members) > MAX_MEMBERS:
        raise ValueError("members is a map of at most 99 accounts")
    ports: dict[int, str] = {}
    nets: dict[int, str] = {}
    uids: dict[int, str] = {}
    for name, m in members.items():
        if not isinstance(name, str) or not NAME_RE.match(name):
            raise ValueError(f"{name!r} is not an account name")
        if not isinstance(m, dict) or set(m) != {
            "uid",
            "port",
            "net",
            "slots",
            "admin",
        }:
            raise ValueError(f"member {name}: uid, port, net, slots, admin")
        uid, port, net, slots, admin = (
            m["uid"],
            m["port"],
            m["net"],
            m["slots"],
            m["admin"],
        )
        if type(uid) is not int or not 1000 <= uid < 60000:
            raise ValueError(f"member {name}: uid {uid!r}")
        if type(port) is not int or not FIRST_PORT <= port <= LAST_PORT:
            raise ValueError(
                f"member {name}: port {port!r} is outside {FIRST_PORT}-{LAST_PORT}"
            )
        if type(net) is not int or not 0 <= net < NETS:
            raise ValueError(f"member {name}: net {net!r}")
        if type(slots) is not int or not 0 <= slots <= 4096:
            raise ValueError(f"member {name}: slots {slots!r}")
        if type(admin) is not bool:
            raise ValueError(f"member {name}: admin is true or false")
        for what, table, key in (
            ("port", ports, port),
            ("net", nets, net),
            ("uid", uids, uid),
        ):
            if key in table:
                raise ValueError(f"members {table[key]} and {name} share {what} {key}")
            table[key] = name
    return doc


def load_team(path: str | None = None) -> dict[str, Any] | None:
    """The registry, or None when this is a personal box (no file). A file that is there and not trustworthy is an error that stops every
    operation but hello: a team box whose membership cannot be read is not a personal box."""
    path = path or REGISTRY
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        return None
    except OSError as e:
        raise refused(f"{path}: {e.strerror}", "team-file") from e
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        if (
            not stat.S_ISREG(st.st_mode)
            or st.st_uid != OWNER
            or st.st_mode & 0o022
            or st.st_size > MAX_REGISTRY
        ):
            raise refused(
                f"{path} must be a small regular file owned by root and writable only by root",
                "team-file",
            )
        data = f.read(MAX_REGISTRY + 1)
    try:
        return validate(json.loads(data.decode(), object_pairs_hook=_no_duplicates))
    except (ValueError, UnicodeDecodeError) as e:
        raise refused(f"{path}: {e}", "team-file") from e


def save_team(doc: dict[str, Any], path: str | None = None) -> None:
    """Atomically replace the registry (the caller holds the team lock)."""
    path = path or REGISTRY
    validate(doc)
    tmp = f"{path}.new"
    fd = os.open(
        tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644
    )
    with os.fdopen(fd, "w") as f:
        os.fchmod(f.fileno(), 0o644)
        json.dump(doc, f, sort_keys=True, separators=(",", ":"))
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


@contextlib.contextmanager
def locked(path: str) -> Generator[None]:
    os.makedirs(os.path.dirname(path), mode=0o755, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def member_of(
    peer: PeerLike, team: dict[str, Any]
) -> tuple[str, dict[str, Any]] | None:
    """(name, entry) of the member this peer is: the entry's uid must be the peer's and the account database must still say the same
    name for that uid (a uid reused by another login is not the member)."""
    try:
        name = pwd.getpwuid(peer.uid).pw_name
    except KeyError:
        return None
    entry = team["members"].get(name)
    if entry is None or entry["uid"] != peer.uid:
        return None
    return name, entry


def require_member(
    peer: PeerLike,
) -> tuple[dict[str, Any] | None, tuple[str, dict[str, Any]] | None]:
    """(team, member) for an account's request: a personal box gives (None, None); a team box refuses a stranger."""
    team = load_team()
    if team is None:
        return None, None
    found = member_of(peer, team)
    if found is None:
        who = pwd.getpwuid(peer.uid).pw_name if _known(peer.uid) else f"uid {peer.uid}"
        raise refused(
            f"{who} is not a member of this team box: ask an administrator to run `sudo frostline team add {who}`",
            "not-member",
        )
    return team, found


def _known(uid: int) -> bool:
    try:
        pwd.getpwuid(uid)
        return True
    except KeyError:
        return False


def admit(peer: PeerLike, op: str) -> None:
    """On a team box every request of an account but hello and team.show comes from a member; root is always let in."""
    if peer.uid == 0 or op in PUBLIC_OPS_IN_TEAM_MODE:
        return
    require_member(peer)


def is_team_box() -> bool:
    """whether this box has a team (its registry exists). A registry that is there and cannot be trusted raises: a team box whose membership
    cannot be read is not a personal box."""
    return load_team() is not None


def net_of(uid: int) -> int:
    """The forward address range of an account: its `net` in the registry. Without a team (a personal box) or for an account that is not a member
    it is the uid's own (modulo the number of ranges), so two accounts that attach to one box get different ranges, and `Firewall.activate`
    refuses an address another uid's rule holds. The service writes it into the account's namespace record, where its core and agents read it."""
    team = load_team()
    if team is not None:
        for e in team["members"].values():
            if e["uid"] == uid:
                return int(e["net"])
    return uid % NETS


def is_admin(peer: PeerLike) -> bool:
    if peer.uid == 0:
        return True
    team = load_team()
    found = member_of(peer, team) if team else None
    return bool(found and found[1]["admin"])


# ---- the slot table -------------------------------------------------------------------------------------------------------------


def _alive(pid: object, start: object) -> bool:
    return type(pid) is int and type(start) is int and N.start_time(pid) == start


def _entries(dirpath: str | None = None) -> list[dict[str, Any]]:
    """Every live slot (a slot whose worker and supervisor are both gone is removed on the way)."""
    out: list[dict[str, Any]] = []
    dirpath = dirpath or SLOTS_DIR
    try:
        uids = os.listdir(dirpath)
    except FileNotFoundError:
        return out
    for u in uids:
        d = os.path.join(dirpath, u)
        try:
            names = os.listdir(d)
        except OSError:
            continue
        for n in names:
            path = os.path.join(d, n)
            try:
                with open(path) as f:
                    e = json.load(f)
            except (OSError, ValueError):
                with contextlib.suppress(OSError):
                    os.unlink(path)
                continue
            if not isinstance(e, dict) or not (
                _alive(e.get("pid"), e.get("start"))
                or _alive(e.get("child"), e.get("child_start"))
            ):
                with contextlib.suppress(OSError):
                    os.unlink(path)
                continue
            e["path"] = path
            out.append(e)
    return out


def counts(uid: int, dirpath: str | None = None) -> tuple[int, int]:
    """(this account's devices, the box's): the runtime's own chores (INTERNAL_DEVICES) are not counted"""
    live = [e for e in _entries(dirpath) if e.get("device") not in INTERNAL_DEVICES]
    return sum(1 for e in live if e.get("uid") == uid), len(live)


def internal_held(uid: int, dirpath: str | None = None) -> int:
    return sum(
        1
        for e in _entries(dirpath)
        if e.get("uid") == uid and e.get("device") in INTERNAL_DEVICES
    )


def holds_any(uid: int, dirpath: str | None = None) -> bool:
    """the account runs something the arbiter counted (a device or a chore)"""
    return any(e.get("uid") == uid for e in _entries(dirpath))


# What a member's devices need before the kernel drops the files they run from and reads them again, nonstop. MEASURED lab 5,
# 12-06, canon 4.38.27, a large dev-client app, relaunch + look + swipe on every device at once under MemoryHigh, bytes read from
# disk in about 160 s: 4 devices in 5.1 GiB 26 and 10 GB (unlimited: 0 and 1), 3 in 5.1 GiB 8.5 and 0.5, 2 in 5.1 GiB 0, 2 in
# 3.5 GiB 13, 1 in 2.5 GiB 30. So: about 1 GiB a device plus 2 GiB of files all of them run from (the iOS shared cache among them).
# That is a floor for light apps, not a fit: that app had no backend. With live content (CI proof, 12-05, 4 devices, 42 flows) it
# passed 5 in 12.7 GiB and 40 in 22.5 GiB, and the floor admitted both. The floor stays: a large app's figure would refuse light
# apps that run well.
SHARE_SHARED_GIB = 2.0
SHARE_DEVICE_GIB = 1.0


def share_of(team: dict[str, Any], entry: dict[str, Any]) -> dict[str, int]:
    """A member's memory share and what it comes from: the MemoryHigh its slice gets (slice_limits), the member count, the slot
    total, the box's memory and the most devices a slot is given for, an upper bound for light apps (never less than one: a lone
    device in a small share is slowed, not refused). Sums only: no other member is named."""
    total = sum(m["slots"] for m in team["members"].values())
    box = memory_total()
    high = slice_limits(entry["slots"], total, box)[1]
    fits = max(1, int((high / GIB - SHARE_SHARED_GIB) // SHARE_DEVICE_GIB))
    return {
        "memory_high": high,
        "memory_devices": fits,
        "members": len(team["members"]),
        "total_slots": total,
        "box_memory": box,
    }


def check_room(
    peer: PeerLike,
    team: dict[str, Any],
    name: str,
    entry: dict[str, Any],
    dirpath: str | None = None,
) -> None:
    held, box = counts(peer.uid, dirpath)
    if entry["slots"] == 0:
        raise refused(
            f"{name} may not run devices on this box (0 slots): ask an administrator, sudo frostline team set {name} --slots N",
            "slots",
        )
    if held >= entry["slots"]:
        raise refused(
            f"{name} already runs {held} device{'s' if held != 1 else ''}, the limit for this account"
            " (`frostline down` one, or ask an administrator to raise it: sudo frostline team set NAME --slots N)",
            "slots",
        )
    if team["box_slots"] == 0:
        raise refused(
            "this box takes no devices (its limit is 0): sudo frostline team box --slots N",
            "slots",
        )
    if box >= team["box_slots"]:
        raise refused(
            f"this box already runs {box} devices, its limit (`frostline team ls --devices` shows who holds them)",
            "slots",
        )
    share = share_of(team, entry)
    if held >= share["memory_devices"]:
        fits, members = share["memory_devices"], share["members"]
        raise refused(
            f"{name}'s memory share ({share['memory_high'] / GIB:.1f} GiB: {entry['slots']} of {share['total_slots']} device slots"
            f" among {members} member{'s' if members != 1 else ''} of the box's {share['box_memory'] / GIB:.1f} GiB) holds"
            f" at most {fits} device{'s' if fits != 1 else ''} and {held} {'is' if held == 1 else 'are'} up: more would thrash. That"
            " bound is for light apps; a large app with live content can need about 4.5 GiB a device. An"
            " administrator gives it more: sudo frostline team remove NAME for a member that runs no devices, or team set"
            f" {name} --slots N (frostline limits)",
            "slots",
        )


def take_slot(
    peer: PeerLike,
    device: str | None,
    dirpath: str | None = None,
    lock: str | None = None,
) -> str:
    """Reserve a slot for the `supervise` that this worker is about to start (a personal box: recorded, never refused). The reservation is the worker's
    (pid + start time); `slot_child` adds the supervisor once it exists, so a service restart that leaves the supervisor running
    still counts it."""
    team, found = require_member(peer)
    name = (
        found[0] if found else pwd.getpwuid(peer.uid).pw_name
    )  # a personal box records the slot too: no cap, but the listing and the forward lease read it
    if device is not None and not DEVICE_RE.match(device):
        raise refused("a device label is a plain name")
    dirpath = dirpath or SLOTS_DIR
    with locked(lock or SLOT_LOCK):
        if team is not None and found is not None:
            if device in INTERNAL_DEVICES:
                # a chore of the runtime is not a slot, but it is not free either: one at a time, and none for a paused member
                if found[1]["slots"] == 0 or internal_held(peer.uid, dirpath) >= 1:
                    raise refused(
                        f"{found[0]} already runs its background job, or is paused (0 slots)",
                        "slots",
                    )
            else:
                check_room(peer, team, found[0], found[1], dirpath)
        d = os.path.join(dirpath, str(peer.uid))
        os.makedirs(d, mode=0o700, exist_ok=True)
        path = os.path.join(d, str(os.getpid()))
        _write_entry(
            path,
            {
                "uid": peer.uid,
                "member": name,
                "pid": os.getpid(),
                "start": N.start_time(os.getpid()),
                "unit": _unit_of(peer.cgroup),
                "device": device,
                "since": int(time.time()),
            },
        )
        return path


def _unit_of(cgroup: str) -> str:
    last = cgroup.rstrip("/").rsplit("/", 1)[-1]
    return last if last.startswith("ios-linux-app-") else ""


def _write_entry(path: str, entry: dict[str, Any]) -> None:
    tmp = path + ".new"
    with open(tmp, "w") as f:
        json.dump(entry, f)
    os.replace(tmp, path)


def slot_child(path: str | None, pid: int) -> None:
    if path is None:
        return
    try:
        with open(path) as f:
            e = json.load(f)
        e["child"], e["child_start"] = pid, N.start_time(pid)
        _write_entry(path, e)
    except (OSError, ValueError):
        pass


def release_slot(path: str | None) -> None:
    if path:
        with contextlib.suppress(OSError):
            os.unlink(path)


# ---- reading operations ---------------------------------------------------------------------------------------------------------


def describe(name: str, e: dict[str, Any]) -> dict[str, Any]:
    return {k: e[k] for k in ("uid", "port", "net", "slots", "admin")} | {"name": name}


def op_team_show(
    conn: socket.socket | None, peer: PeerLike, req: dict[str, Any], fds: list[int]
) -> dict[str, Any]:
    team = load_team()
    if team is None:
        return {"ok": True, "team": False}
    found = member_of(peer, team) if peer.uid else None
    held, box = counts(peer.uid) if found else (0, len(_entries()))
    return {
        "ok": True,
        "team": True,
        "member": describe(*found) if found else None,
        "held": held,
        "box_held": box,
        "box_slots": team["box_slots"],
    }


def op_slot_status(
    conn: socket.socket | None, peer: PeerLike, req: dict[str, Any], fds: list[int]
) -> dict[str, Any]:
    team, found = require_member(peer)
    if team is None or found is None:
        return {"ok": True, "free": True}
    name, entry = found
    held, box = counts(peer.uid)
    out: dict[str, Any] = {
        "ok": True,
        "held": held,
        "slots": entry["slots"],
        "box_held": box,
        "box_slots": team["box_slots"],
        "free": True,
        **share_of(team, entry),
    }
    pressure = pressure_of(peer.uid, time.time())
    if pressure is not None:
        out["pressure"] = pressure
    try:
        check_room(peer, team, name, entry)
    except N.Refused as e:
        out.update(free=False, code=e.code, why=str(e))
    return out


def op_devices_list(
    conn: socket.socket | None, peer: PeerLike, req: dict[str, Any], fds: list[int]
) -> dict[str, Any]:
    if peer.uid:
        require_member(peer)
    everyone = bool(req.get("all"))
    if everyone and not is_admin(peer):
        raise refused(
            "only an administrator may list every member's devices", "permission"
        )
    rows = []
    for e in sorted(_entries(), key=lambda x: (x.get("uid", 0), x.get("since", 0))):
        if not everyone and e.get("uid") != peer.uid:
            continue
        rows.append(
            {
                "member": e.get("member"),
                "uid": e.get("uid"),
                "unit": e.get("unit"),
                "device": e.get("device"),
                "pid": e.get("child") or e.get("pid"),
                "since": e.get("since"),
                "kind": "device",
            }
        )
    return {"ok": True, "devices": rows}


def serve_state(pw: pwd.struct_passwd) -> str:
    """`active`, `enabled` or `off`: what the member's own manager says about its serve."""
    if (
        as_member(
            pw,
            [
                "/usr/bin/systemctl",
                "--user",
                "is-active",
                "--quiet",
                "frostline-serve.service",
            ],
            10,
        ).returncode
        == 0
    ):
        return "active"
    enabled = as_member(
        pw,
        [
            "/usr/bin/systemctl",
            "--user",
            "is-enabled",
            "--quiet",
            "frostline-serve.service",
        ],
        10,
    )
    return "enabled" if enabled.returncode == 0 else "off"


def op_team_ls(
    conn: socket.socket | None, peer: PeerLike, req: dict[str, Any], fds: list[int]
) -> dict[str, Any]:
    if not is_admin(peer):
        raise refused("only an administrator may list the team", "permission")
    team = load_team()
    if team is None:
        raise refused("this is a personal box: no team", "no-team")
    rows = []
    for name in sorted(team["members"]):
        e = team["members"][name]
        try:
            state = serve_state(pwd.getpwuid(e["uid"]))
        except (KeyError, OSError, subprocess.SubprocessError, N.Refused):
            state = "unknown"  # a member that stopped its own manager does not stop the listing
        rows.append(describe(name, e) | {"held": counts(e["uid"])[0], "serve": state})
    return {
        "ok": True,
        "box_slots": team["box_slots"],
        "box_held": counts(-1)[1],
        "members": rows,
    }


# ---- running things as a member -------------------------------------------------------------------------------------------------


def member_env(pw: pwd.struct_passwd) -> dict[str, str]:
    run = f"/run/user/{pw.pw_uid}"
    return {
        "PATH": "/usr/sbin:/usr/bin:/sbin:/bin",
        "LANG": "C",
        "HOME": pw.pw_dir,
        "USER": pw.pw_name,
        "LOGNAME": pw.pw_name,
        "XDG_RUNTIME_DIR": run,
        "DBUS_SESSION_BUS_ADDRESS": f"unix:path={run}/bus",
        "FROSTLINE_HOME": N.KIT,
    }


def as_member(
    pw: pwd.struct_passwd,
    argv: list[str],
    timeout: float = 30,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """One fixed command, run as the member with no capability, its own groups, a clean environment; output truncated. It leads its own
    process group, and a timeout kills the whole group (a member that stops its own manager or `systemctl` cannot stall root's call)."""
    try:
        proc = subprocess.Popen(
            argv,
            user=pw.pw_uid,
            group=pw.pw_gid,
            extra_groups=os.getgrouplist(pw.pw_name, pw.pw_gid),
            env=(member_env(pw) | (env or {})),
            cwd="/",
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
            start_new_session=True,
        )
    except OSError as e:
        raise refused(f"{argv[0]}: {e.strerror}", "os") from e
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as e:
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.communicate()
        raise refused(
            f"{argv[0]} for {pw.pw_name} took more than {timeout:.0f} s", "timeout"
        ) from e
    finally:
        with contextlib.suppress(OSError):
            os.killpg(
                proc.pid, signal.SIGKILL
            )  # nothing the command left behind outlives the call
    return subprocess.CompletedProcess(
        argv, proc.returncode, out[: 64 << 10], err[: 4 << 10]
    )


def in_user_manager(
    pw: pwd.struct_passwd, argv: list[str], timeout: float = 60
) -> subprocess.CompletedProcess[str]:
    """A command that talks to the member's core, run as a transient unit of the MEMBER'S OWN manager (systemd-run --user --pipe): it is in the
    member's slice and cgroup, as the core and the launcher require of a caller ("log in through systemd"), not in root's service."""
    run = [
        "/usr/bin/systemd-run",
        "--user",
        "--pipe",
        "--wait",
        "--collect",
        "--quiet",
        f"--setenv=FROSTLINE_HOME={N.KIT}",
        f"--property=RuntimeMaxSec={int(timeout)}",
        "--",
        *argv,
    ]
    return as_member(pw, run, timeout + 15)


def wait_manager(pw: pwd.struct_passwd, seconds: float = 30) -> None:
    """The member's systemd --user manager (lingering starts it): its bus socket exists."""
    bus = f"/run/user/{pw.pw_uid}/bus"
    end = time.monotonic() + seconds
    while not os.path.exists(bus):
        if time.monotonic() > end:
            raise refused(
                f"{pw.pw_name}'s user manager did not start (loginctl enable-linger {pw.pw_name}; systemctl status user@{pw.pw_uid})",
                "manager",
            )
        time.sleep(0.2)


def systemctl_user(
    pw: pwd.struct_passwd, *words: str, timeout: float = 60
) -> subprocess.CompletedProcess[str]:
    return as_member(pw, ["/usr/bin/systemctl", "--user", *words], timeout)


def root_run(argv: list[str], timeout: float = 600) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            argv,
            env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C"},
            cwd="/",
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise refused(f"{argv[0]}: {e}", "os") from e


def front() -> str:
    return N.WRAPPER


# ---- members --------------------------------------------------------------------------------------------------------------------


def account(name: object) -> pwd.struct_passwd:
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise refused(
            "an account name is lowercase letters, digits, - and _", "bad-name"
        )
    try:
        pw = pwd.getpwnam(name)
    except KeyError as e:
        raise refused(
            f"this box has no account {name}: create it first (sudo adduser {name})",
            "bad-name",
        ) from e
    if not 1000 <= pw.pw_uid < 60000:
        raise refused(
            f"{name} is a system account: only people join a team", "bad-name"
        )
    if not os.path.isabs(pw.pw_dir) or not os.path.isdir(pw.pw_dir):
        raise refused(f"{name} has no home folder ({pw.pw_dir})", "bad-name")
    return pw


def first_free(used: set[int], lo: int, hi: int, what: str) -> int:
    for n in range(lo, hi + 1):
        if n not in used:
            return n
    raise refused(f"all {hi - lo + 1} {what} are taken: remove a member first", "full")


def op_team_add(
    conn: socket.socket | None, peer: PeerLike, req: dict[str, Any], fds: list[int]
) -> dict[str, Any]:
    """Make `name` a member (idempotent), as root: registry, store view, lingering, the serve identity made as the member, its units."""
    pw = account(req.get("name"))
    with locked(TEAM_LOCK):
        team = load_team()
        if team is None:
            raise refused(
                "this is a personal box: `sudo frostline team box --slots N --admin NAME` makes it a team box, with NAME as its first administrator",
                "no-team",
            )
        members = team["members"]
        entry = members.get(pw.pw_name)
        if entry is not None and entry["uid"] != pw.pw_uid:
            raise refused(
                f"{pw.pw_name} is on the team with another uid ({entry['uid']}): remove it first",
                "exists",
            )
        if entry is None:
            used = {m["port"] for m in members.values()}
            port = req.get(
                "port"
            )  # the migration keeps the port a member's laptops already dial
            if port is None:
                port = first_free(used, FIRST_PORT, LAST_PORT, "member ports")
            elif (
                type(port) is not int
                or not FIRST_PORT <= port <= LAST_PORT
                or port in used
            ):
                raise refused(
                    f"port {port!r} is not free in {FIRST_PORT}-{LAST_PORT}",
                    "bad-request",
                )
            entry = {
                "uid": pw.pw_uid,
                "port": port,
                "net": first_free(
                    {m["net"] for m in members.values()}, 0, NETS - 1, "address ranges"
                ),
                "slots": min(DEFAULT_MEMBER_SLOTS, team["box_slots"]),
                "admin": bool(req.get("admin", False)),
            }
            members[pw.pw_name] = entry
            save_team(team)
    pin = prepare_member(pw)
    return {
        "ok": True,
        "member": describe(pw.pw_name, entry) | {"pin": pin, "serve": serve_state(pw)},
    }


TASKS_PER_SLOT = 4096  # a launch unit's own TasksMax (runner/launch.py)


def memory_total() -> int:
    with open("/proc/meminfo") as f:
        return int(f.readline().split()[1]) * 1024


def slice_limits(
    slots: int, total_slots: int, mem_total: int | None = None
) -> tuple[int, int, int]:
    """(MemoryMax, MemoryHigh, TasksMax) of a member's user slice: its share of the box's memory by its slots among all members' slots, never
    more than 90% of the box, with MemoryHigh a tenth under it so reclaim starts before the kill. Everything the member runs counts, apps and
    ssh included. This is the hard bound; the slots only count the devices a member's launcher asked for."""
    if mem_total is None:
        mem_total = memory_total()
    share = max(1, slots) / max(1, total_slots, slots)
    cap = int(
        0.9 * share * mem_total
    )  # the members' shares add up to at most 90% of the box
    return cap, cap * 9 // 10, (max(1, slots) + 1) * TASKS_PER_SLOT


GIB = 1 << 30
CGROUP_USERS = "/sys/fs/cgroup/user.slice"
BUILD_LEASE = os.path.join(
    proto.RUN_DIR, "build.json"
)  # who holds the box's one shared-cache build now (frostline_buildlease.py)
BUILD_LOCK = os.path.join(proto.RUN_DIR, "build.lock")
SLICES_LOCK = os.path.join(
    proto.RUN_DIR, "slices.lock"
)  # one worker at a time makes ceilings (a team operation, the tick, a lease's start or end)
LEASE_GRACE_S = 600  # after a build lease the member's ceiling goes back to its share even if its use is over it, once this long has passed
DEFERRED = os.path.join(
    proto.RUN_DIR, "slices.deferred"
)  # present while a ceiling waits for the member's use to fall under it
BUILD_CEILING = (
    22 * GIB
)  # a build's slice ceiling: its launch unit gets 20 GiB (the cap of unit_memory_max), 2 GiB are for the rest of the slice
BUILD_NEED = (
    20 * GIB
)  # free memory a build starts on (MEASURED 17.4 GiB peak for a new key, lab 3, 12-01)


def _read_int(path: str) -> int | None:
    try:
        with open(path) as f:
            text = f.read().strip()
        return None if text == "max" else int(text)
    except (OSError, ValueError):
        return None


def slice_usage(uid: int, root: str | None = None) -> int | None:
    """What the member's slice holds that reclaim cannot hand back at once (anonymous memory, shared memory, the kernel's own): the number
    a lowered ceiling must stay over. Cached file pages are not counted: the kernel drops them when the ceiling falls."""
    base = os.path.join(root or CGROUP_USERS, f"user-{uid}.slice")
    try:
        with open(os.path.join(base, "memory.stat")) as f:
            stat_ = {k: int(v) for k, v in (line.split() for line in f if line.strip())}
    except (OSError, ValueError):
        return None
    if "anon" not in stat_:
        return _read_int(os.path.join(base, "memory.current"))
    return stat_["anon"] + stat_.get("shmem", 0) + stat_.get("kernel", 0)


def slice_ceiling(uid: int, root: str | None = None) -> int | None:
    """The MemoryMax the member's slice has now (None: none)."""
    return _read_int(
        os.path.join(root or CGROUP_USERS, f"user-{uid}.slice", "memory.max")
    )


# ---- memory pressure of a member's slice (DESIGN-density-2x-psi) ---------------------------------------------------------------
# The share is a floor for light apps (SHARE_*): a large app with live content can pass it and then re-read its own files nonstop. The
# kernel says so itself: the slice's PSI `some` averages and its `memory.events` `high` count. The tick samples them once a minute for
# members that hold a slot and keeps an hour; `slot.status` answers with the summary and one plain line when the slice was held at its
# limit and stalled. Files under RUN_DIR/pressure/UID.json (tmpfs, root's, one worker at a time per tick), never read by the account.
PRESSURE_DIR = os.path.join(proto.RUN_DIR, "pressure")
PRESSURE_EVERY_S = 60
PRESSURE_KEEP_S = 3600
PRESSURE_WINDOW_S = 300  # `memory.high` hits are counted over this long
# PROVISIONAL: the only two data points (CI proof, 12-05, 4 devices, 42 flows, one run per arm) are IO pressure 46% (5/42) and 24%
# (40/42); this sits between them. The report always shows the numbers; replace the constant when two runs per arm exist.
PRESSURE_WARN_PCT = 25.0
PRESSURE_FIELDS = ("mem10", "mem60", "io10", "io60")


def _psi_some(path: str) -> tuple[float, float] | None:
    """(avg10, avg60) of the `some` line of a PSI file; None when the file is missing or has no PSI (kernel without psi=1)"""
    try:
        with open(path) as f:
            for line in f:
                words = line.split()
                if words[:1] == ["some"]:
                    kv = dict(w.split("=", 1) for w in words[1:] if "=" in w)
                    return float(kv["avg10"]), float(kv["avg60"])
    except (OSError, ValueError, KeyError):
        pass
    return None


def _events_high(path: str) -> int | None:
    try:
        with open(path) as f:
            for line in f:
                words = line.split()
                if len(words) == 2 and words[0] == "high":
                    return int(words[1])
    except (OSError, ValueError):
        pass
    return None


def pressure_sample(
    uid: int, now: float, root: str | None = None
) -> dict[str, Any] | None:
    """One reading of the member's slice, or None when the account has no slice now"""
    base = os.path.join(root or CGROUP_USERS, f"user-{uid}.slice")
    if not os.path.isdir(base):
        return None
    out: dict[str, Any] = {
        "t": now,
        "cur": _read_int(os.path.join(base, "memory.current")),
        "high": _read_int(os.path.join(base, "memory.high")),
        "ev": _events_high(os.path.join(base, "memory.events")),
    }
    for name, fname in (("mem", "memory.pressure"), ("io", "io.pressure")):
        got = _psi_some(os.path.join(base, fname))
        out[name + "10"], out[name + "60"] = got if got else (None, None)
    return out


def _pressure_file(uid: int, dirpath: str | None = None) -> str:
    return os.path.join(dirpath or PRESSURE_DIR, f"{int(uid)}.json")


def pressure_history(
    uid: int, now: float, dirpath: str | None = None
) -> list[dict[str, Any]]:
    """the samples of the last hour, oldest first (a file that is missing or damaged is no history)"""
    try:
        with open(_pressure_file(uid, dirpath)) as f:
            rows = json.load(f)
    except (OSError, ValueError):
        return []
    if not isinstance(rows, list):
        return []
    return [
        r
        for r in rows
        if isinstance(r, dict)
        and isinstance(r.get("t"), (int, float))
        and 0 <= now - r["t"] <= PRESSURE_KEEP_S
    ]


def pressure_record(
    uid: int,
    now: float,
    dirpath: str | None = None,
    root: str | None = None,
) -> bool:
    """Take one sample of the member's slice into its hour. False when the account has no slice."""
    sample = pressure_sample(uid, now, root)
    if sample is None:
        return False
    dirpath = dirpath or PRESSURE_DIR
    os.makedirs(dirpath, mode=0o700, exist_ok=True)
    rows = pressure_history(uid, now, dirpath) + [sample]
    path = _pressure_file(uid, dirpath)
    tmp = f"{path}.{os.getpid()}"
    with open(tmp, "w") as f:
        json.dump(rows[-(PRESSURE_KEEP_S // PRESSURE_EVERY_S) :], f)
    os.replace(tmp, path)
    return True


def pressure_due(now: float, dirpath: str | None = None) -> bool:
    """whether the tick should sample now: on a team box, once a minute (the stamp is touched by every sampling pass)"""
    try:
        if not is_team_box():
            return False
    except N.Refused:  # a registry that cannot be trusted stops everything but hello: no reason to fork
        return False
    try:
        stamp = os.stat(os.path.join(dirpath or PRESSURE_DIR, ".stamp")).st_mtime
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return now - stamp >= PRESSURE_EVERY_S - 5


def pressure_sweep(
    now: float,
    dirpath: str | None = None,
    slots: str | None = None,
    root: str | None = None,
) -> int:
    """The tick's sampling pass: every member that holds a slot gets one sample; history of members that hold none ages out. Returns how many
    members were sampled."""
    dirpath = dirpath or PRESSURE_DIR
    os.makedirs(dirpath, mode=0o700, exist_ok=True)
    held = {int(e["uid"]) for e in _entries(slots) if type(e.get("uid")) is int}
    sampled = sum(1 for uid in sorted(held) if pressure_record(uid, now, dirpath, root))
    for name in os.listdir(dirpath):
        if (
            name.endswith(".json")
            and name[:-5].isdigit()
            and int(name[:-5]) not in held
        ):
            if not pressure_history(int(name[:-5]), now, dirpath):
                with contextlib.suppress(OSError):
                    os.unlink(os.path.join(dirpath, name))
        # a writer's temp file left by a crash between write and replace
        elif re.fullmatch(r"[0-9]+\.json\.[0-9]+", name):
            with contextlib.suppress(OSError):
                if (
                    now - os.stat(os.path.join(dirpath, name)).st_mtime
                    > PRESSURE_EVERY_S
                ):
                    os.unlink(os.path.join(dirpath, name))
    with open(os.path.join(dirpath, ".stamp"), "w"):
        pass
    os.utime(os.path.join(dirpath, ".stamp"), (now, now))
    return sampled


def _level(sample: dict[str, Any]) -> tuple[float, str] | None:
    """the worse of memory and IO `some` avg60 in a sample, with its name; None without PSI"""
    seen = [
        (sample[k], word)
        for k, word in (("mem60", "memory reclaim"), ("io60", "disk reads"))
        if isinstance(sample.get(k), (int, float))
    ]
    return max(seen) if seen else None


def pressure_of(
    uid: int,
    now: float,
    dirpath: str | None = None,
    root: str | None = None,
) -> dict[str, Any] | None:
    """What the account's own slice says now, with its last hour behind it. None when the account has no slice. `warn` is one plain
    line, "" when nothing is wrong: the slice was held at memory.high in the last five minutes AND stalled over PRESSURE_WARN_PCT."""
    live = pressure_sample(uid, now, root)
    if live is None:
        return None
    rows = pressure_history(uid, now, dirpath) + [live]
    window = [r for r in rows if now - r["t"] <= PRESSURE_WINDOW_S]
    evs = [r["ev"] for r in window if isinstance(r.get("ev"), int)]
    hits = max(0, evs[-1] - evs[0]) if len(evs) >= 2 else 0
    peaks = [lv[0] for lv in map(_level, rows) if lv]
    out: dict[str, Any] = {
        "psi": _level(live) is not None,
        "samples": len(rows) - 1,
        "memory_current": live["cur"],
        "memory_high": live["high"],
        "memory_some_avg60": live["mem60"],
        "io_some_avg60": live["io60"],
        "peak_avg60_1h": max(peaks) if peaks else None,
        "high_events_5m": hits,
        "warn": "",
    }
    level = _level(live)
    if level and hits > 0 and level[0] >= PRESSURE_WARN_PCT:
        out["warn"] = (
            f"your devices are re-reading files: your account's memory sat at its limit {hits} time{'' if hits == 1 else 's'} in the last"
            f" 5 minutes and {level[1]} stalled {level[0]:.0f}% of the last minute; run fewer devices at once, or ask an administrator"
            " for a bigger share (frostline limits)"
        )
    return out


def build_lease_of(uid: int) -> int | None:
    """The ceiling the member's slice has while it holds the box's build lease (frostline_buildlease), else None."""
    try:
        with open(BUILD_LEASE) as f:
            rec = json.load(f)
    except (OSError, ValueError):
        return None
    if (
        isinstance(rec, dict)
        and rec.get("uid") == uid
        and type(rec.get("ceiling")) is int
        and _alive(rec.get("pid"), rec.get("start"))
    ):
        return int(rec["ceiling"])
    return None


def devices_of(uid: int, dirpath: str | None = None) -> list[str]:
    """The names of what the account runs now (a chore of the runtime is named as one)."""
    return sorted(
        f"{e.get('device') or 'the default device'}"
        + (" (a background job)" if e.get("device") in INTERNAL_DEVICES else "")
        for e in _entries(dirpath)
        if e.get("uid") == uid
    )


def fits(uid: int, wanted_max: int, wanted_high: int) -> bool:
    """A ceiling may be put on the member's slice when it does not lower the one in force under what the member holds now: the kernel ends a
    process of a slice that is over its ceiling and cannot reclaim, so a lowered ceiling must never land under the running work."""
    used, now = slice_usage(uid), slice_ceiling(uid)
    return used is None or now is None or wanted_max >= now or used <= wanted_high


def apply_slice(
    uid: int,
    name: str,
    slots: int,
    total_slots: int,
    only_if_fits: bool = True,
) -> dict[str, Any] | None:
    """Put the member's ceiling in force. A ceiling that would fall under what the member runs is not applied (None is returned for an applied
    one, else what waited): it is made again by the next team operation, the service's tick, or the end of a build lease."""
    mem, high, tasks = slice_limits(slots, total_slots)
    lease = build_lease_of(uid)
    if lease is not None and lease > mem:  # the box's build runs in this slice now
        mem, high = lease, lease * 9 // 10
    if only_if_fits and not fits(uid, mem, high):
        return {
            "name": name,
            "wanted": mem,
            "in_force": slice_ceiling(uid),
            "in_use": slice_usage(uid),
        }
    done = root_run(
        [
            "/usr/bin/systemctl",
            "set-property",
            f"user-{uid}.slice",
            f"MemoryMax={mem}",
            f"MemoryHigh={high}",
            f"TasksMax={tasks}",
        ],
        60,
    )
    if done.returncode:
        raise refused(f"limiting {name}'s slice failed: {_last(done)}", "slice")
    return None


def read_deferred() -> dict[str, dict[str, Any]]:
    try:
        with open(DEFERRED) as f:
            return {w["name"]: w for w in json.load(f)}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def reapply_slices(grace: float | None = None) -> list[dict[str, Any]]:
    """Every member's ceiling again: a share depends on everyone's slots, so it is made again whenever a member joins, leaves or changes.
    A ceiling that would fall under a member's running work waits (returned, and DEFERRED says so until it is applied). GRACE: a ceiling
    that was raised for a build and does not fit yet is held back this long at most, then it is the share, whatever runs (the build's
    allowance is not a place to keep a member's other work)."""
    with locked(SLICES_LOCK):
        team = load_team()
        waiting: list[dict[str, Any]] = []
        before = read_deferred()
        now = time.time()
        if team is not None:
            total = sum(m["slots"] for m in team["members"].values())
            for name, m in sorted(team["members"].items()):
                with contextlib.suppress(N.Refused):
                    late = apply_slice(m["uid"], name, m["slots"], total)
                    if late is None:
                        continue
                    old = before.get(name, {})
                    late["since"] = old.get("since", now)
                    late["grace"] = grace if grace is not None else old.get("grace")
                    if (
                        late["grace"] is not None
                        and now - late["since"] >= late["grace"]
                    ):
                        late = apply_slice(
                            m["uid"], name, m["slots"], total, only_if_fits=False
                        )
                    if late is not None:
                        waiting.append(late)
        try:
            if waiting:
                os.makedirs(os.path.dirname(DEFERRED), mode=0o755, exist_ok=True)
                with open(DEFERRED, "w") as f:
                    json.dump(waiting, f)
            else:
                os.unlink(DEFERRED)
        except OSError:
            pass
        return waiting


def drop_stale_lease() -> bool:
    """A lease record whose worker is gone: removed, but only while nobody holds the build lock (the next holder writes its record after it
    takes the lock, so a record seen while the lock is free is nobody's). True when one was removed."""
    try:
        fd = os.open(
            BUILD_LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600
        )
    except OSError:
        return False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        if not os.path.exists(BUILD_LEASE):
            return False
        with contextlib.suppress(OSError):
            os.unlink(BUILD_LEASE)
        return True
    finally:
        os.close(fd)


def reconcile(force: bool = False) -> None:
    """The service's tick: ceilings that waited for a member's work to end, and a build lease whose holder died without giving it back."""
    stale = drop_stale_lease()
    if force or stale or os.path.exists(DEFERRED):
        reapply_slices()


def check_ceiling_fits(team: dict[str, Any], name: str) -> None:
    """`team set NAME --slots N` on a member whose running work would not fit the new ceiling is refused, naming what runs: the ceiling is the
    kernel's bound and it ends what is over it, so a cap is never lowered under a running device (a lowered cap on a box with room is
    the administrator's to ask again once the devices are down)."""
    m = team["members"][name]
    total = sum(x["slots"] for x in team["members"].values())
    mem, high, _ = slice_limits(m["slots"], total)
    if fits(m["uid"], mem, high):
        return
    used = slice_usage(m["uid"]) or 0
    running = devices_of(m["uid"])
    best = next(
        (
            n
            for n in range(m["slots"] + 1, 4 * max(total, 1) + 1)
            if fits(
                m["uid"],
                *slice_limits(n, total - m["slots"] + n)[:2],
            )
        ),
        None,
    )
    raise refused(
        f"{name} runs {', '.join(running) or 'work'} ({used / GIB:.1f} GiB in use): {m['slots']} slot"
        f"{'s' if m['slots'] != 1 else ''} would give {name} a {mem / GIB:.1f} GiB ceiling and the kernel would end it. "
        + (
            f"`frostline down` {name}'s devices first, or keep at least {best} slots"
            if best
            else f"`frostline down` {name}'s devices first"
        ),
        "slots-in-use",
    )


def start_first_setup(pw: pwd.struct_passwd) -> None:
    """The member's own shared cache and views (setup's first launch builds them: about three minutes of CPU, once per kit): in the
    background, in the member's own manager, so the first `up` is not the uncached one. Already running or already done is no error."""
    systemctl_user(pw, "reset-failed", "frostline-first-setup.service", timeout=10)
    as_member(
        pw,
        [
            "/usr/bin/systemd-run",
            "--user",
            "--collect",
            "--quiet",
            "--unit=frostline-first-setup",
            f"--setenv=FROSTLINE_HOME={N.KIT}",
            "--property=Nice=10",
            # #2174: setup starts the shared-cache build detached and returns; the unit's default control-group kill ended that
            # build with setup (MEASURED lab 4: the worker started, wrote nothing, gone with the unit), so no member's cache
            # was ever built. Stopping the unit signals setup alone, as frostline-core.service does.
            "--property=KillMode=process",
            "--",
            front(),
            "setup",
        ],
        30,
    )


def prepare_member(pw: pwd.struct_passwd) -> str:
    """Everything a member needs that is not the registry: store view, lingering, state folder, serve identity, units. Returns the pin."""
    done = root_run(
        [
            "/usr/bin/python3",
            "-B",
            os.path.join(N.HERE, "frostline_store.py"),
            "attach",
            "--account",
            pw.pw_name,
        ],
        300,
    )
    if done.returncode:
        raise refused(
            f"attaching {pw.pw_name}'s view of the store failed: {_last(done)}", "store"
        )
    root_run(["/usr/bin/loginctl", "enable-linger", pw.pw_name], 30)
    wait_manager(pw)
    state = os.path.join(pw.pw_dir, ".local", "state", "frostline")
    done = as_member(pw, ["/usr/bin/mkdir", "-p", "-m", "0700", state])
    if done.returncode:
        raise refused(f"making {state} as {pw.pw_name} failed: {_last(done)}", "os")
    done = as_member(pw, [front(), "_serve-identity"], 30)
    try:
        pin = str(json.loads(done.stdout.strip().splitlines()[-1])["pin"])
        if not re.fullmatch(r"[0-9a-f]{64}", pin):
            raise ValueError("pin")
    except (ValueError, KeyError, IndexError, TypeError) as e:
        raise refused(
            f"{pw.pw_name}'s serve identity could not be made: {_last(done)}", "serve"
        ) from e
    reapply_slices()
    done = systemctl_user(pw, "daemon-reload")
    # A call made before the account joined: its core was refused at every start until the start limit failed the socket. A failed
    # unit stays failed and keeps its count, so the join below would be refused too. Fails harmlessly for a unit that never ran.
    systemctl_user(pw, "reset-failed", "frostline-core.service", *MEMBER_UNITS)
    done = systemctl_user(pw, "enable", "--now", *MEMBER_UNITS)
    if done.returncode:
        raise refused(f"starting {pw.pw_name}'s units failed: {_last(done)}", "units")
    # A core that ran before the account was a member (the installing account's own after `team box`, or an account that used the box
    # alone) was started under the box as it was then, and its devices never report a first frame (lab 9, 12-02: the administrator's
    # `up` stalled at launch-returned while every member's own, whose core started after the join, was ready in 20 s). `enable --now`
    # leaves a running core alone, so it is restarted here: the socket stays with systemd, devices are launch units of the manager and
    # are not touched, and with one up the core is left until its next update (as `sync` does).
    if not counts(pw.pw_uid)[0]:
        done = systemctl_user(pw, "try-restart", "frostline-core.service")
        if done.returncode:
            raise refused(
                f"restarting {pw.pw_name}'s core failed: {_last(done)}", "units"
            )
    start_first_setup(pw)
    return pin


def _last(done: subprocess.CompletedProcess[str]) -> str:
    """The last line a member's program said, as plain text: it reaches root's terminal, so no control character passes."""
    text = (done.stderr or done.stdout or "").strip().splitlines()
    line = text[-1][:300] if text else f"exit {done.returncode}"
    return "".join(c if c.isprintable() else "?" for c in line)


def op_team_remove(
    conn: socket.socket | None, peer: PeerLike, req: dict[str, Any], fds: list[int]
) -> dict[str, Any]:
    """Take a member off the team. The registry entry goes FIRST (every later request of the member is refused at once, and nothing a
    member does to its own manager can keep it a member); then everything it runs is ended from root's side, step by step, each step
    reported when it fails and none stopping the rest."""
    name = req.get("name")
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise refused(
            "an account name is lowercase letters, digits, - and _", "bad-name"
        )
    force = bool(req.get("force"))
    with locked(TEAM_LOCK):
        team = load_team()
        if team is None or name not in team["members"]:
            raise refused(f"{name} is not on this team", "no-such-member")
        entry = team["members"][name]
        held = counts(entry["uid"])[0]
        if held and not force:
            raise refused(
                f"{name} runs {held} device{'s' if held != 1 else ''}: have them `frostline down`, or add --force",
                "member-busy",
            )
        del team["members"][name]
        save_team(team)
    problems = end_member(entry["uid"], name)
    return {
        "ok": True,
        "removed": name,
        "ended": {"devices": held},
        "problems": problems,
    }


def kill_pid(pid: object, start: object) -> bool:
    """SIGKILL a process that is still the one the slot named (same start time), through a pidfd opened before the check is repeated."""
    if type(pid) is not int or not _alive(pid, start):
        return False
    try:
        fd = os.pidfd_open(pid)
    except OSError:
        return False
    try:
        if not _alive(pid, start):
            return False
        signal.pidfd_send_signal(fd, signal.SIGKILL)
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


def end_member(uid: int, name: str) -> list[str]:
    """Everything of the account's on this box, ended from root's side and by uid (the passwd entry may be gone or renamed): its
    supervisors and leases, its user manager and slice, its namespace and store view, its limits and lingering. Its home and state stay."""
    problems: list[str] = []

    def step(what: str, fn: Callable[[], Any]) -> None:
        try:
            fn()
        except (
            N.Refused,
            OSError,
            subprocess.SubprocessError,
            ValueError,
            KeyError,
        ) as e:
            problems.append(f"{what}: {e}")

    for e in _entries():
        if e.get("uid") == uid:
            kill_pid(e.get("child"), e.get("child_start"))
            kill_pid(e.get("pid"), e.get("start"))
            release_slot(e.get("path"))
    step(
        "stop the user manager",
        lambda: root_run(["/usr/bin/systemctl", "stop", f"user@{uid}.service"], 90),
    )
    step(
        "kill what is left in the slice",
        lambda: root_run(
            [
                "/usr/bin/systemctl",
                "kill",
                "--kill-whom=all",
                "--signal=SIGKILL",
                f"user-{uid}.slice",
            ],
            60,
        ),
    )

    def forget() -> None:
        N.make_account_dir(uid)
        with open(os.path.join(N.account_dir(uid), "lock"), "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            N.down_ns(uid)

    step("forget the namespace", forget)

    def detach_view() -> None:
        done = root_run(
            [
                "/usr/bin/python3",
                "-B",
                os.path.join(N.HERE, "frostline_store.py"),
                "detach",
                "--uid",
                str(uid),
            ],
            60,
        )
        if done.returncode:
            raise refused(_last(done), "store")

    step("detach the store view", detach_view)
    step(
        "disable the store view's boot unit",
        lambda: root_run(
            ["/usr/bin/systemctl", "disable", f"frostline-store@{uid}.service"], 60
        ),
    )
    step(
        "remove the slice limits",
        lambda: root_run(["/usr/bin/systemctl", "revert", f"user-{uid}.slice"], 60),
    )
    step(
        "turn lingering off",
        lambda: root_run(["/usr/bin/loginctl", "disable-linger", str(uid)], 30),
    )
    step("share the slices again", reapply_slices)
    return problems


def op_team_set(
    conn: socket.socket | None, peer: PeerLike, req: dict[str, Any], fds: list[int]
) -> dict[str, Any]:
    """Change a cap or an admin flag; with `init` it makes a personal box a team box, the named account its first administrator."""
    name = req.get("name")
    box = req.get("box_slots")
    init = req.get("init")
    created: pwd.struct_passwd | None = None
    slice_of: tuple[str, Any] | None = None
    with locked(TEAM_LOCK):
        team = load_team()
        if team is None:
            if init is None or type(box) is not int:
                raise refused(
                    "this is a personal box: `team box --slots N --admin NAME` makes it a team box",
                    "no-team",
                )
            created = account(init)
            others = sorted(
                {
                    str(e.get("member") or e.get("uid"))
                    for e in _entries()
                    if e.get("uid") != created.pw_uid
                }
            )
            if others:  # they would be strangers the moment the team exists: their devices end first
                raise refused(
                    "other accounts run devices on this box ("
                    + ", ".join(others)
                    + "): they `frostline down --all` first, then add them with `team add`",
                    "busy",
                )
            team: dict[str, Any] = {"v": 1, "box_slots": box, "members": {}}
            team["members"][created.pw_name] = {
                "uid": created.pw_uid,
                "port": req["port"] if type(req.get("port")) is int else FIRST_PORT,
                "net": 0,
                "slots": min(DEFAULT_MEMBER_SLOTS, box),
                "admin": True,
            }
        elif type(box) is int:
            team["box_slots"] = box
        if name is not None:
            if name not in team["members"]:
                raise refused(f"{name} is not on this team", "no-such-member")
            if "slots" in req:
                team["members"][name]["slots"] = req["slots"]
                slice_of = (name, req["slots"])
                check_ceiling_fits(team, name)  # before anything is saved or applied
            if "admin" in req:
                team["members"][name]["admin"] = req["admin"]
        try:
            save_team(team)
        except ValueError as e:
            raise refused(str(e), "bad-request") from e
    waiting: list[dict[str, Any]] = []
    if slice_of is not None or type(box) is int:
        waiting = reapply_slices()
    out: dict[str, Any] = {"ok": True, "box_slots": team["box_slots"]}
    if waiting:  # other members whose share fell under what they run: applied when their work ends (the service's tick)
        out["waiting"] = [
            f"{w['name']}: ceiling {w['wanted'] / GIB:.1f} GiB, in use {(w['in_use'] or 0) / GIB:.1f} GiB, applied when it fits"
            for w in waiting
        ]
    if created is not None:
        out["member"] = describe(created.pw_name, team["members"][created.pw_name]) | {
            "pin": prepare_member(created)
        }
        out["processes"] = hide_processes()
    elif name is not None:
        out["member"] = describe(name, team["members"][name])
    return out


# #2134: on a team box /proc is hidepid=invisible,gid=frostline-proc, so a member sees only its own dumpable processes. No account
# and no process of a member holds the group (not even the core: root ruling 12-07, B'), and hide_processes refuses a group that has
# members. The change is safe while devices run, so it needs no idle box and restarts nothing (MEASURED, sec-hardening-08: hidepid
# off and on again under a live device, then look, tap, record, down): a device tree has its own procfs (D314) and the core asks the
# namespace service about what the host mount hides from it.
FSTAB = "/etc/fstab"
MOUNTINFO = "/proc/self/mountinfo"
PROC_GROUP = "frostline-proc"
HIDEPID = "hidepid=invisible"  # with the group's gid=, what hide_processes sets


def proc_options(mountinfo: str) -> set[str]:
    """the super options of the host's /proc (the last mount on /proc wins)"""
    found: set[str] = set()
    for line in mountinfo.splitlines():
        pre, sep, post = line.partition(" - ")
        fields = pre.split()
        if (
            sep
            and len(fields) > 4
            and fields[4] == "/proc"
            and post.split()[:1] == ["proc"]
        ):
            found = set(post.split()[2].split(",")) if len(post.split()) > 2 else set()
    return found


def proc_hidden(options: set[str], gid: int) -> bool:
    return (
        bool({"hidepid=invisible", "hidepid=2"} & options) and f"gid={gid}" in options
    )


def fstab_hiding(text: str, gid: int) -> str:
    """fstab with one /proc line: the last /proc line's own options (nosuid, nodev, noexec...) kept, hidepid=invisible and the
    group's gid set (any other /proc line goes)"""
    keep, kept = [], ["defaults"]
    for ln in text.splitlines():
        if not ln.lstrip().startswith("#") and ln.split()[1:3] == ["/proc", "proc"]:
            kept = [
                o
                for o in (ln.split() + ["defaults"])[3].split(",")
                if not o.startswith(("hidepid=", "gid="))
            ] or ["defaults"]
        else:
            keep.append(ln)
    keep.append(f"proc /proc proc {','.join([*kept, HIDEPID, f'gid={gid}'])} 0 0")
    return "\n".join(keep) + "\n"


def hide_processes() -> str:
    """Root: the box's /proc hidden between members (#2134), the mount first, then fstab, so a box never boots into a mount it
    could not make. -> 'hidden' | 'already' | 'failed: WHY' (said, never raised: the team change it rides on is already saved)."""
    if root_run(["/usr/sbin/groupadd", "--system", "-f", PROC_GROUP], 60).returncode:
        return f"failed: could not make the {PROC_GROUP} group"
    group = grp.getgrnam(PROC_GROUP)
    members = [
        *group.gr_mem,
        *(p.pw_name for p in pwd.getpwall() if p.pw_gid == group.gr_gid),
    ]
    if members:  # a member of the group, supplementary or by its passwd entry, sees every process of the box
        return f"failed: {PROC_GROUP} has members ({', '.join(members)}): each would see every process; remove them"
    with open(MOUNTINFO) as f:
        already = proc_hidden(proc_options(f.read()), group.gr_gid)
    if not already:
        done = root_run(
            ["/usr/bin/mount", "-o", f"remount,{HIDEPID},gid={group.gr_gid}", "/proc"],
            60,
        )
        if done.returncode:
            return f"failed: could not remount /proc: {_last(done)}"
    with open(FSTAB) as f:
        text = f.read()
    new = fstab_hiding(text, group.gr_gid)
    if new != text:
        tmp = FSTAB + ".frostline.tmp"
        with open(tmp, "w") as f:
            f.write(new)
        os.chmod(tmp, 0o644)
        os.replace(tmp, FSTAB)
    return "already" if already else "hidden"


def op_team_sync(
    conn: socket.socket | None, peer: PeerLike, req: dict[str, Any], fds: list[int]
) -> dict[str, Any]:
    """After a kit switch (root, the installer): every member's own units pick up the new kit. A member whose devices are up keeps its
    running units until its next update; a unit that is not running is not started, except the cleanup timer, which members
    who joined before MEMBER_UNITS had it lack."""
    team = load_team()
    if team is None:
        return {"ok": True, "restarted": [], "skipped": []}
    done: list[str] = []
    skipped: list[str] = []
    for name in sorted(team["members"]):
        e = team["members"][name]
        try:
            pw = pwd.getpwuid(e["uid"])
        except KeyError:
            skipped.append(name)
            continue
        if pw.pw_name != name:
            skipped.append(name)
            continue
        # the member's view of the shared store: made again when the store was (the installer rebuilds it after a teardown, and a view of
        # an older store is not mounted); idempotent while it is there
        try:
            attached = root_run(
                [
                    "/usr/bin/python3",
                    "-B",
                    os.path.join(N.HERE, "frostline_store.py"),
                    "attach",
                    "--account",
                    name,
                ],
                300,
            )
        except N.Refused:
            attached = None  # a hang or a failure of one member's mount is that member's: the others still get their units
        if attached is None or attached.returncode:
            skipped.append(name)
            continue
        if not os.path.exists(f"/run/user/{pw.pw_uid}/bus"):
            skipped.append(
                name
            )  # no manager running: its units start with its next login (its view is made already)
            continue
        if counts(e["uid"])[0]:
            skipped.append(name)
            continue
        try:
            systemctl_user(pw, "daemon-reload", timeout=30)
            systemctl_user(pw, "enable", "--now", CLEANUP_TIMER, timeout=60)
            systemctl_user(
                pw,
                "try-restart",
                "frostline-core.service",
                "frostline-serve.service",
                "frostline-mcp-broker.service",
                "frostline-forward-broker.service",
                timeout=60,
            )
            start_first_setup(
                pw
            )  # the new kit's views and shared cache, built by the member's own account in the background
        except N.Refused:
            skipped.append(
                name
            )  # a manager that does not answer is that member's, not the install's, to fix
            continue
        done.append(name)
    return {
        "ok": True,
        "restarted": done,
        "skipped": skipped,
        "processes": hide_processes(),
    }


ENROLL_ACTIONS = ("mint", "revoke")


def op_team_enroll(
    conn: socket.socket | None, peer: PeerLike, req: dict[str, Any], fds: list[int]
) -> dict[str, Any]:
    """The member's own front, `_enroll ACTION VALUE`, run as the member: the invite is minted by the member's core, which keeps its own
    token store, and root never holds a code."""
    team = load_team()
    name, action, value = req.get("name"), req.get("action"), req.get("value")
    if team is None or not isinstance(name, str) or name not in team["members"]:
        raise refused(f"{name} is not on this team", "no-such-member")
    if (
        action not in ENROLL_ACTIONS
        or not isinstance(value, str)
        or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", value)
    ):
        raise refused("enroll takes mint or revoke and one plain word", "bad-request")
    pw = pwd.getpwuid(team["members"][name]["uid"])
    wait_manager(pw)
    done = in_user_manager(pw, [front(), "_team-enroll", action, value], 60)
    if done.returncode:
        raise refused(f"{name}'s core refused: {_last(done)}", "enroll")
    try:
        result = json.loads(done.stdout)
    except ValueError as e:
        raise refused(f"{name}'s core answered something unreadable", "enroll") from e
    return {"ok": True, "result": result}


def rows(
    op_cls: Callable[..., Any],
    not_device: Callable[[PeerLike], bool],
    is_root: Callable[[PeerLike], bool],
) -> dict[str, Any]:
    """The rows this module adds to nsd.OPS (nsd builds them with its own Op class and predicates)."""
    import frostline_buildlease as BL  # these import this module: only once it is whole
    import frostline_fwlease as FLS

    def member(p: PeerLike) -> bool:
        return p.uid != 0 and not_device(p)

    def root_or_member(p: PeerLike) -> bool:
        return is_root(p) or member(p)

    table = {
        "team.show": op_cls(op_team_show, root_or_member),
        "slot.status": op_cls(op_slot_status, member),
        "devices.list": op_cls(op_devices_list, root_or_member),
        "team.ls": op_cls(op_team_ls, root_or_member),
        "team.add": op_cls(op_team_add, is_root),
        "team.remove": op_cls(op_team_remove, is_root),
        "team.set": op_cls(op_team_set, is_root),
        "team.enroll": op_cls(op_team_enroll, is_root),
        "team.sync": op_cls(op_team_sync, is_root),
        "forward.lease": op_cls(FLS.op_forward_lease, member),
        "build.lease": op_cls(BL.op_build_lease, member),
    }
    return table


def select_ready(fd: int, seconds: float = 0) -> bool:
    return bool(select.select([fd], [], [], seconds)[0])


def main(argv: list[str]) -> int:
    print("frostline_arbiter.py is a module of frostline_nsd.py", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
