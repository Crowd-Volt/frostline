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
import errno
import fcntl
import grp
import json
import math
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
from collections.abc import Callable, Generator, Iterable
from types import ModuleType
from typing import Any, Protocol

import frostline_cgroup
import frostline_nsproto as proto
import frostline_store_mode as store_mode

REGISTRY = "/etc/frostline/team.json"
NAME_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}\Z")
DEVICE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
MAX_REGISTRY = 64 << 10
OWNER = 0  # who must own the registry (root; the unit tests name themselves)
FIRST_PORT, LAST_PORT = 7401, 7499
MAX_MEMBERS = 99
NETS = 99  # forward address ranges 127.(100+net).*.*: net 0..98 (127.199 stays unused)
DEFAULT_BOX_SLOTS = 24
DEFAULT_MEMBER_SLOTS = 6
SLOTS_DIR = os.path.join(proto.RUN_DIR, "slots")
SLOT_LOCK = os.path.join(proto.RUN_DIR, "slots.lock")
QUEUE_DIR = os.path.join(
    proto.RUN_DIR, "queue"
)  # the waiting `supervise` spawns (`up --queue`): queue/<uid>/<worker pid>
QUEUE_DEFAULT_S = 600
QUEUE_MAX_S = 1800  # the service clamps a client's bound to this, whatever it sends
QUEUE_PER_MEMBER = 4
QUEUE_PER_BOX = 64
QUEUE_GRACE_S = 60.0  # a ticket this long past its bound is out of line whatever its worker does (REV-2646 #1)
QUEUE_TICK_S = 1.0  # how often a waiting worker looks again (under SLOT_LOCK) and checks that its caller is still there
TEAM_LOCK = os.path.join(proto.RUN_DIR, "team.lock")
# A member whose sync waits for its own jobs to end ({uid: when it began to wait}), and the lock a sync and the tick that finishes
# a waiting one hold: a core restart ended a member's shared-cache build (lab 7, 12-14: users-check found no cache)
TEAM_SYNC_DUE = os.path.join(proto.RUN_DIR, "team-sync.json")
TEAM_SYNC_KIT = os.path.join(proto.RUN_DIR, "team-sync.kit")  # whose sync wrote it
TEAM_SYNC_LOCK = os.path.join(proto.RUN_DIR, "team-sync.lock")
SWITCH_LOCK = "/etc/frostline/core-switch.lock"  # install.sh CORE_HOLD_SH: no core starts under it
TEAM_SYNC_WAIT_S = 1800  # the longest a member's restart waits for its jobs (a build's lease lasts at most 30 minutes)
SILENT_S = 5  # how long a sync waits for each member's systemd (a reload takes 0.1 s: MEASURED 12-23, 4 CPUs under load)
BOOST_DIR = os.path.join(
    proto.RUN_DIR, "boost"
)  # the launch-boost tokens' locks (op_boost_lease)
BOOST_TTL_S = (
    12.0  # the longest a launch boost lasts (DESIGN-share-launch-boost.md section 2)
)
BOOST_TICK_S = 0.5  # how often a holder's worker looks at its peer
BOOST_FAIR_S = (
    2 * BOOST_TTL_S
)  # how long a refused account counts as waiting, and a released one as just served (SEC-2500 LOW-1)
BOOST_SWITCH = "/etc/frostline/share-boost"  # the admin's off switch: holding 0, no token is given (SEC-2500 LOW-2)
BOOST_SWITCH_OWNER = 0  # who must own the switch (root; the unit tests name themselves)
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
def locked(path: str, wait: bool = True) -> Generator[bool]:
    """hold PATH's lock for the block; WAIT False: do not wait for it, the block gets False when another holds it"""
    os.makedirs(os.path.dirname(path), mode=0o755, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
            return
        yield True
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


def _entries_read(dirpath: str | None = None) -> list[dict[str, Any]]:
    """Every live slot, read without the slot lock: removes nothing (a slot being written is skipped; _entries, under the lock, tidies)."""
    out: list[dict[str, Any]] = []
    dirpath = dirpath or SLOTS_DIR
    try:
        uids = os.listdir(dirpath)
    except OSError:
        return out
    for u in uids:
        try:
            names = os.listdir(os.path.join(dirpath, u))
        except OSError:
            continue
        for n in names:
            if n.endswith(".new"):  # a slot being written (_write_slot)
                continue
            try:
                with open(os.path.join(dirpath, u, n)) as f:
                    e = json.load(f)
            except (OSError, ValueError):
                continue
            if isinstance(e, dict) and (
                _alive(e.get("pid"), e.get("start"))
                or _alive(e.get("child"), e.get("child_start"))
            ):
                out.append(e)
    return out


def _entries(dirpath: str | None = None) -> list[dict[str, Any]]:
    """Every live slot (a slot whose worker and supervisor are both gone is removed on the way). A slot being written (_write_slot)
    belongs to its writer while that process lives."""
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
            if n.endswith(".new"):
                pid, _, start = n.removesuffix(".new").partition(".")
                if not pid.isdigit() or str(N.start_time(int(pid))) != start:
                    with contextlib.suppress(OSError):
                        os.unlink(path)
                continue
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


def internal_work(uid: int, dirpath: str | None = None) -> tuple[int, bool]:
    """The runtime's own work the account runs now, which its core's restart would end: (its chores' slots, internal_held: the
    shared-cache build, prewarm order, the launch-services pass; whether it holds or waits for the box's build lease: a build waits
    for memory before it takes its slot). counts() leaves both out."""
    building = build_lease_of(uid) is not None or build_wait_of(uid) > 0
    return internal_held(uid, dirpath), building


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
    """A member's memory share and what it comes from: the MemoryLow its slice gets (slice_limits: memory the kernel keeps for the member
    under contention), the box-wide ceiling it may borrow up to, the member count, the slot total, the box's memory and the most devices
    the share is given for, an upper bound for light apps (never less than one: a lone device in a small share is slowed, not refused).
    Past that count a device runs on borrowed memory (check_room). Sums only: no other member is named."""
    total = sum(m["slots"] for m in team["members"].values())
    box = memory_total()
    cap, low, _ = slice_limits(entry["slots"], total, box)
    fits = max(1, int((low * 9 // 10 / GIB - SHARE_SHARED_GIB) // SHARE_DEVICE_GIB))
    return {
        "memory_share": low,
        "memory_cap": cap,
        "memory_ceiling": slice_ceiling(entry["uid"]) or cap,
        "memory_devices": fits,
        "members": len(team["members"]),
        "total_slots": total,
        "box_memory": box,
    }


def member_full(name: str, held: int) -> str:
    """the refusal of a member at its own cap"""
    return (
        f"{name} already runs {held} device{'s' if held != 1 else ''}, the limit for this account"
        " (`frostline down` one, or ask an administrator to raise it: sudo frostline team set NAME --slots N)"
    )


def check_room(
    peer: PeerLike,
    team: dict[str, Any],
    name: str,
    entry: dict[str, Any],
    dirpath: str | None = None,
    reserve: int | None = None,
    uncached: bool = False,
) -> bool:
    """Refuse a device the member or the box has no room for; True when it runs past the member's share, on borrowed memory. RESERVE
    and UNCACHED: the member's core's memory figure for this device (inside_room)."""
    held, box = counts(peer.uid, dirpath)
    if entry["slots"] == 0:
        raise refused(
            f"{name} may not run devices on this box (0 slots): ask an administrator, sudo frostline team set {name} --slots N",
            "slots",
        )
    if held >= entry["slots"]:
        raise refused(member_full(name, held), "slots")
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
    if held < share["memory_devices"]:
        inside_room(team, peer.uid, name, reserve, uncached, dirpath)
        return False
    why = unbounded(team, peer.uid)
    if why:
        raise refused(
            f"{name}'s memory share holds at most {share['memory_devices']} devices and {held} are up. This box lends no memory past"
            f" a share until what an account can leave behind in shared memory is bounded ({why}): an administrator runs"
            " install.sh --team again (frostline limits)",
            "slots",
        )
    terms = borrow_terms(
        share["box_memory"], share["memory_cap"], peer.uid, dirpath=dirpath
    )
    room = min(terms)
    if room >= BORROW_NEED:
        return True  # past its share, on memory nobody uses now: the kernel takes it back first when its owners need it
    fits, members = share["memory_devices"], share["members"]
    young = sum(starting(dirpath, per=1).values())
    back = (
        f" ({young} device{'s' if young != 1 else ''} still starting {'hold' if young != 1 else 'holds'} part of it: it comes back within about"
        f" {START_WINDOW_S // 60} minutes, as they finish starting)"
        if young
        else ""
    )
    if room == terms[2] and room < min(terms[:2]):
        # REV-SEC-2532 L2: the member's own ceiling is the bound. The box may show memory available: the other members' shares hold it,
        # cached files included, and what an owner holds inside its share is not lent (F3)
        short = (
            f"the other members' shares hold the rest of the box, cached files included (what a member holds inside its share is not"
            f" lent): {max(room, 0) / GIB:.1f} GiB is left under {name}'s ceiling,"
        )
        thrash, when = "", "the other members use less"
    else:
        short = f"the box is short: {max(room, 0) / GIB:.1f} GiB free to borrow,"
        thrash, when = " More would thrash.", "the box has room"
    building = build_note(peer)
    if building:  # root 12-10 (lab 9 canary-lite): memory a build holds comes back when it ends; an owner's use does not
        thrash, when = f"{thrash} {building}", "the shared-cache build ends"
    raise refused(
        f"{name}'s memory share ({share['memory_share'] / GIB:.1f} GiB: {entry['slots']} of {share['total_slots']} device slots"
        f" among {members} member{'s' if members != 1 else ''} of the box's {share['box_memory'] / GIB:.1f} GiB) holds"
        f" at most {fits} device{'s' if fits != 1 else ''} and {held} {'is' if held == 1 else 'are'} up, and {short}"
        f" {BORROW_NEED / GIB:.0f} GiB needed{back}.{thrash} That bound is for light apps; a large app with live content can need about 4.5 GiB"
        f" a device. Retry when {when}, or an administrator gives it more: sudo frostline team remove NAME for a member that runs no"
        f" devices, or team set {name} --slots N (frostline limits)",
        "slots",
    )


# A device past its member's share borrows memory nobody uses now: what the box has available (/proc/meminfo MemAvailable, cached
# files included: the kernel drops them), less the part kept for the box's own services (the box less the members' cap), and no more
# than the room under user.slice's ceiling. A device is given 2 GiB of it: the share's 1 GiB a device and as much again for slack.
BORROW_NEED = 2 << 30
# What a device still starting will take that MemAvailable and the slices' usage do not show yet: the core's figure for a cached device
# at admission (frostline_core.CACHED_BOOT_RAM_GB, 0.59-0.63 GB measured). Without it, several `up`s past a share within a start window
# all passed against the same free memory (DESIGN-team-mem F2). An uncached device takes more (2.3-2.5 GB), and one that has already
# charged its memory inside the window is counted twice: the figure is the common case, not a bound.
STARTING_DEVICE = 768 << 20
# The core's own memory figure for a device it starts (frostline_core.device_budget: DEVICE_RAM_GB 1.5 + RAM_RESERVE_GB 1.0 for a cached
# device), the least a device inside its share is admitted on. The core sends more for a device without the shared cache (2.5 + 1.0),
# for its own devices still starting and for a shared-cache build it runs (frostline_launch supervise --reserve).
DEVICE_RESERVE = 5 << 29  # 2.5 GiB


def returnable(team: dict[str, Any], uid: int, root: str | None = None) -> int:
    """What lowering the other members' ceilings to their shares can hand back: what each holds past its share (a member holding the
    build lease is left out: its ceiling is the lease's, not its share's)."""
    users = root or CGROUP_USERS
    out = 0
    for e in team["members"].values():
        if e["uid"] != uid and build_lease_of(e["uid"]) is None:
            out += max(
                0,
                (slice_usage(e["uid"], users) or 0) - share_of(team, e)["memory_share"],
            )
    return out


def inside_room(
    team: dict[str, Any],
    uid: int,
    name: str,
    reserve: int | None,
    uncached: bool,
    dirpath: str | None = None,
) -> None:
    """SEC-2510-12 MED-1, REV-2510-12 N1: a device inside its member's share is admitted without the borrow test (the borrowers' ceilings
    fall for it, DESIGN-team-mem F1), but only while the box has its memory once those ceilings fall: MemAvailable, plus what the others
    hold past their shares, less what the others' devices still starting will take, must cover the core's figure for it (RESERVE, its
    own starting devices and build included; never less than DEVICE_RESERVE and its own starting devices). Memory held outside the members' slices (an
    administrator's work, scheduled jobs until they run in the members' slices, a box service past its part) is not handed back by
    lowering a ceiling: without this test such a box admitted devices into a box-wide memory kill."""
    coming = starting(dirpath, per=STARTING_DEVICE)
    # REV-SEC-2510-12-delta LOW-1: the floor counts the member's own starting devices too, so a caller of supervise that is not
    # its core (which puts them in RESERVE) gets no run of admissions against the same MemAvailable
    need = max(DEVICE_RESERVE + coming.get(uid, 0), reserve or 0)
    others = sum(n for u, n in coming.items() if u != uid)
    room = mem_available() + returnable(team, uid) - others
    if room >= need:
        return
    hint = (
        " A device without the shared cache needs about 4 times the memory of one with it: frostline wait --for cache-ready, then"
        " the same up."
        if uncached
        else " Retry when the box has room (frostline limits)."
    )
    raise refused(
        f"{name}'s device fits its memory share, but the box is short of memory: {max(room, 0) / GIB:.1f} GiB free once the members past"
        f" their shares give back what they borrowed{' and the devices still starting have theirs' if others else ''},"
        f" {need / GIB:.1f} GiB needed for this device. The rest is held outside the members' memory (an administrator's work,"
        f" scheduled jobs or the box's services), which no member's ceiling gives back.{hint}",
        "slots",
    )


def mem_available() -> int:
    with open("/proc/meminfo") as f:
        for line in f:
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) * 1024
    return 0


def borrow_room(
    box: int, cap: int, uid: int, root: str | None = None, dirpath: str | None = None
) -> int:
    """the memory a device past its member's share may borrow now (bytes, may be negative): free on the box less the box's own part, no
    more than the room under user.slice's ceiling, and no more than the room under the member's own ceiling (member_ceilings: its share
    and what the others leave idle). The box terms are less STARTING_DEVICE for every device of the box still starting. The member's
    own term is less BORROW_NEED for each of its own: member_ceilings counted each of them as that much used, so its ceiling already
    holds that room for them."""
    return min(borrow_terms(box, cap, uid, root, dirpath))


def borrow_terms(
    box: int, cap: int, uid: int, root: str | None = None, dirpath: str | None = None
) -> tuple[int, int, int]:
    """borrow_room's three terms: (the box's available memory, the room under user.slice, the room under the member's own ceiling)"""
    users = root or CGROUP_USERS
    coming = starting(dirpath, per=STARTING_DEVICE)
    box_coming = sum(coming.values())
    own = (slice_ceiling(uid, users) or cap) - (slice_usage(uid, users) or 0)
    return (
        mem_available() - (box - cap) - box_coming,
        cap - (slice_usage_at(users) or 0) - box_coming,
        own - coming.get(uid, 0) // STARTING_DEVICE * BORROW_NEED,
    )


def take_slot(
    peer: PeerLike,
    device: str | None,
    dirpath: str | None = None,
    lock: str | None = None,
    reserve: int | None = None,
    uncached: bool = False,
    queue: float | None = None,
    waiting: Callable[[dict[str, Any]], bool] | None = None,
    qdir: str | None = None,
) -> tuple[str, bool]:
    """Reserve a slot for the `supervise` that this worker is about to start (a personal box: recorded, never refused). The reservation is the worker's
    (pid + start time); `slot_child` adds the supervisor once it exists, so a service restart that leaves the supervisor running
    still counts it. The flag: the device runs past the member's share, on borrowed memory (recorded in the slot too).
    QUEUE (`up --queue`, seconds): a refusal for a cap or memory that a device's end can free files a ticket instead, and this
    worker waits in line for its turn (wait_in_line); WAITING is called about every QUEUE_TICK_S with the ticket's progress and
    answers False when the caller is gone."""
    team, found = require_member(peer)
    name = (
        found[0] if found else pwd.getpwuid(peer.uid).pw_name
    )  # a personal box records the slot too: no cap, but the listing and the forward lease read it
    if device is not None and not DEVICE_RE.match(device):
        raise refused("a device label is a plain name")
    dirpath = dirpath or SLOTS_DIR
    lock = lock or SLOT_LOCK
    borrowed = False
    ticket = None
    with locked(lock):
        if team is not None and found is not None:
            if device in INTERNAL_DEVICES:
                # a chore of the runtime is not a slot, but it is not free either: one at a time, and none for a paused member
                if found[1]["slots"] == 0:
                    raise refused(f"{found[0]} is paused (0 slots)", "slots")
                if internal_held(peer.uid, dirpath) >= 1:
                    raise refused(
                        f"{found[0]} already runs {proto.CHORE_RUNS}", "slots"
                    )
            else:
                # a figure past all the members' memory is never met: no device's end lifts it, so it is refused, never queued (a
                # ticket that can never be granted would only hold free slots against the others' launches)
                cap = members_cap(memory_total())
                if reserve is not None and reserve > cap:
                    raise refused(
                        f"{found[0]}'s device needs {reserve / GIB:.1f} GiB, more than all the members' memory on this box"
                        f" ({cap / GIB:.1f} GiB): no device's end makes room for it. The figure counts the account's own devices"
                        " still starting: retry once they have started (frostline limits)"
                    )
                try:
                    line_ahead(team, peer.uid, dirpath, qdir, queued=queue is not None)
                    borrowed = check_room(
                        peer, team, found[0], found[1], dirpath, reserve, uncached
                    )
                except N.Refused as e:
                    if queue is None or not queueable(e, team, found[1]):
                        raise
                    ticket = file_ticket(peer, found[0], device, queue, str(e), qdir)
        if ticket is None:
            path = _record_slot(peer, name, device, borrowed, dirpath)
    if ticket is not None:
        path, borrowed = wait_in_line(
            peer,
            team,
            found,
            device,
            ticket,
            waiting,
            dirpath,
            lock,
            reserve,
            uncached,
            qdir,
        )
    if team is not None and found is not None and device not in INTERNAL_DEVICES:
        with contextlib.suppress(
            N.Refused, OSError
        ):  # the tick makes them within 30 s anyway
            reapply_slices()  # the slot just written counts as used (starting): a borrower's ceiling falls before this device needs the room
    return path, borrowed


def _record_slot(
    peer: PeerLike, name: str, device: str | None, borrowed: bool, dirpath: str
) -> str:
    """(under SLOT_LOCK) the slot table's entry for this worker"""
    d = os.path.join(dirpath, str(peer.uid))
    os.makedirs(d, mode=0o700, exist_ok=True)
    path = os.path.join(d, str(os.getpid()))
    _write_slot(
        path,
        {
            "uid": peer.uid,
            "member": name,
            "pid": os.getpid(),
            "start": N.start_time(os.getpid()),
            "unit": _unit_of(peer.cgroup),
            "device": device,
            "since": int(time.time()),
            "borrowed": borrowed,
        },
    )
    return path


# ---- the queue (`up --queue`): a refused `supervise` waits in line in its own worker ----------------------------------------------
# The worker that would have refused files a ticket and waits, holding the launcher's connection: the ticket, the wait and the later
# slot are one connection, so a caller that is gone (pidfd, EOF) or a bound that passes drops the ticket and nothing is ever granted to
# a dead caller. Every decision is taken under SLOT_LOCK. Order: members take turns. Round k holds each member's k-th oldest waiting
# ticket; within a round, the member served from the line longest ago goes first (QUEUE_DIR/turns, one grant number a member), then
# the oldest ticket. A ticket whose member is at its own cap waits without blocking anyone.


def queueable(e: Exception, team: dict[str, Any], entry: dict[str, Any]) -> bool:
    """a refusal a device's end can lift: a cap or memory, not a cap of 0 (a paused member, a box that takes no devices)"""
    return (
        getattr(e, "code", None) == "slots"
        and entry["slots"] > 0
        and team["box_slots"] > 0
    )


def _tickets(qdir: str | None = None) -> list[dict[str, Any]]:
    """(under SLOT_LOCK) every live ticket; a ticket whose worker is gone (that pid with another start time) is removed on the way"""
    out: list[dict[str, Any]] = []
    qdir = qdir or QUEUE_DIR
    try:
        uids = os.listdir(qdir)
    except FileNotFoundError:
        return out
    for u in uids:
        d = os.path.join(qdir, u)
        if not os.path.isdir(d):
            continue
        for n in os.listdir(d):
            if not n.isdigit():  # a ticket being written (.new) is not read
                continue
            path = os.path.join(d, n)
            try:
                with open(path) as f:
                    t = json.load(f)
            except (OSError, ValueError):
                with contextlib.suppress(OSError):
                    os.unlink(path)
                continue
            if (
                not isinstance(t, dict)
                or not _alive(t.get("pid"), t.get("start"))
                or type(t.get("seq")) is not int
            ):
                with contextlib.suppress(OSError):
                    os.unlink(path)
                continue
            until = t.get("until")
            if isinstance(until, (int, float)) and time.time() > until + QUEUE_GRACE_S:
                continue  # REV-2646 #1: past its bound, out of line even if its worker is stuck (its own finally removes it)
            t["path"] = path
            out.append(t)
    return out


def in_line(
    team: dict[str, Any],
    tickets: list[dict[str, Any]],
    held: dict[int, int],
    me: str | None = None,
    now: float | None = None,
    turns: dict[int, int] | None = None,
) -> list[dict[str, Any]]:
    """the tickets that may take a free slot, in their turn: round k is each member's k-th oldest waiting ticket, and within a round
    the member whose last grant from the line is oldest (TURNS: uid -> grant number, none = never) goes first, then the oldest
    ticket. A member that keeps one fresh ticket waiting still waits behind a member served before it. A member at
    its own cap waits out of line (it blocks nobody), and so does another ticket that had its turn but not the memory in the last
    few ticks (it tries again; ME, a ticket's own path, always counts)"""
    turns = turns or {}
    caps = {e["uid"]: e["slots"] for e in team["members"].values()}
    now = time.time() if now is None else now
    index: dict[int, int] = {}
    ranked = []
    for t in sorted(tickets, key=lambda t: t["seq"]):
        uid = t["uid"]
        if held.get(uid, 0) >= caps.get(uid, 0):
            continue
        stuck = t.get("stuck")
        if (
            t["path"] != me
            and isinstance(stuck, (int, float))
            and now - stuck < 3 * QUEUE_TICK_S
        ):
            continue
        ranked.append(((index.get(uid, 0), turns.get(uid, 0), t["seq"]), t))
        index[uid] = index.get(uid, 0) + 1
    return [t for _, t in sorted(ranked, key=lambda r: r[0])]


def _held(dirpath: str | None) -> tuple[dict[int, int], int]:
    held: dict[int, int] = {}
    live = [e for e in _entries(dirpath) if e.get("device") not in INTERNAL_DEVICES]
    for e in live:
        if type(uid := e.get("uid")) is int:
            held[uid] = held.get(uid, 0) + 1
    return held, len(live)


def _turns(qdir: str | None = None) -> dict[int, int]:
    """(under SLOT_LOCK) each member's last grant from the line, as a box-wide grant number"""
    try:
        with open(os.path.join(qdir or QUEUE_DIR, "turns")) as f:
            got = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(got, dict):
        return {}
    return {int(k): v for k, v in got.items() if k.isdigit() and type(v) is int}


def _turn_taken(qdir: str | None, uid: int, members: set[int]) -> None:
    """(under SLOT_LOCK) UID had a grant from the line: it goes last in every round until the others had theirs. Only MEMBERS'
    (uids in the registry) are kept: a new member given a removed one's uid starts as never served"""
    turns = {k: v for k, v in _turns(qdir).items() if k in members}
    turns[uid] = max(turns.values(), default=0) + 1
    _write_entry(
        os.path.join(qdir or QUEUE_DIR, "turns"), {str(k): v for k, v in turns.items()}
    )


def line_ahead(
    team: dict[str, Any],
    uid: int,
    dirpath: str | None = None,
    qdir: str | None = None,
    queued: bool = False,
) -> None:
    """Refuse a spawn that would take a slot the line is owed: while tickets wait, a free slot is theirs first, so a retry loop without
    --queue cannot jump the line (a queued newcomer files a ticket and takes its turn)."""
    tickets = _tickets(qdir)
    if not tickets:
        return
    held, box = _held(dirpath)
    waiting = len(in_line(team, tickets, held, turns=_turns(qdir)))
    free = team["box_slots"] - box
    if waiting and free <= waiting:
        hint = "" if queued else " (`frostline up --queue` waits its turn)"
        raise refused(
            f"this box has {max(free, 0)} free device slot{'s' if free != 1 else ''} and {waiting} launch{'es' if waiting != 1 else ''}"
            f" waiting in line for one{hint}",
            "slots",
        )


def file_ticket(
    peer: PeerLike,
    name: str,
    device: str | None,
    queue: float,
    why: str,
    qdir: str | None = None,
) -> dict[str, Any]:
    """(under SLOT_LOCK) this worker's ticket, at most QUEUE_PER_MEMBER a member, QUEUE_PER_BOX a box, one a (member, device)"""
    qdir = qdir or QUEUE_DIR
    tickets = _tickets(qdir)
    mine = [t for t in tickets if t["uid"] == peer.uid]
    if len(mine) >= QUEUE_PER_MEMBER:
        raise refused(
            f"{why} ({name} already has {len(mine)} launches waiting in line, the most a member may)",
            "slots",
        )
    if device is not None and any(t.get("device") == device for t in mine):
        raise refused(
            f"{why} (a launch of device {device} already waits in line)", "slots"
        )
    if len(tickets) >= QUEUE_PER_BOX:
        raise refused(
            f"{why} ({len(tickets)} launches already wait in line, the most this box takes)",
            "slots",
        )
    os.makedirs(qdir, mode=0o700, exist_ok=True)
    seq = max([t["seq"] for t in tickets] + [_last_seq(qdir)]) + 1
    _write_entry(os.path.join(qdir, "seq"), {"seq": seq})
    now = time.time()
    d = os.path.join(qdir, str(peer.uid))
    os.makedirs(d, mode=0o700, exist_ok=True)
    t = {
        "uid": peer.uid,
        "member": name,
        "pid": os.getpid(),
        "start": N.start_time(os.getpid()),
        "seq": seq,
        "device": device,
        "since": now,
        "until": now + max(0.0, min(float(queue), QUEUE_MAX_S)),
        "why": why,
    }
    t["path"] = os.path.join(d, str(os.getpid()))
    _write_entry(t["path"], {k: v for k, v in t.items() if k != "path"})
    return t


def _ticket_set(path: str, **fields: float) -> None:
    """(under SLOT_LOCK) fields of a waiting ticket, read and written whole (another worker's ticket among them)"""
    try:
        with open(path) as f:
            t = json.load(f)
    except (OSError, ValueError):
        return
    if isinstance(t, dict):
        _write_entry(path, t | fields)


def _last_seq(qdir: str) -> int:
    try:
        with open(os.path.join(qdir, "seq")) as f:
            v = json.load(f).get("seq")
        return v if type(v) is int else 0
    except (OSError, ValueError, AttributeError):
        return 0


def wait_in_line(
    peer: PeerLike,
    team: dict[str, Any] | None,
    found: tuple[str, dict[str, Any]] | None,
    device: str | None,
    ticket: dict[str, Any],
    waiting: Callable[[dict[str, Any]], bool] | None,
    dirpath: str,
    lock: str,
    reserve: int | None,
    uncached: bool,
    qdir: str | None,
) -> tuple[str, bool]:
    """Wait for the ticket's turn; then the slot is this worker's as take_slot would have made it. The ticket is gone however this
    ends: granted, the caller gone, the bound passed (refused with the last reason and the time waited)."""
    assert team is not None and found is not None
    why = ticket["why"]
    try:
        while True:
            with locked(lock):
                team = load_team()
                entry = None if team is None else team["members"].get(found[0])
                if team is None or entry is None or entry["uid"] != peer.uid:
                    raise refused(
                        f"{found[0]} is no longer a member of this team box",
                        "not-member",
                    )
                if (
                    entry["slots"] <= 0 or team["box_slots"] <= 0
                ):  # REV-2646 #7: no wait lifts a cap of 0
                    raise refused(
                        f"{found[0]} may not run devices on this box now (its cap or the box's is 0): ask an administrator",
                        "slots",
                    )
                tickets = _tickets(qdir)
                held, box = _held(dirpath)
                line = in_line(
                    team, tickets, held, me=ticket["path"], turns=_turns(qdir)
                )
                pos = next(
                    (i for i, t in enumerate(line) if t["path"] == ticket["path"]), None
                )
                free = team["box_slots"] - box
                if pos is not None and pos < free:
                    try:
                        borrowed = check_room(
                            peer, team, found[0], entry, dirpath, reserve, uncached
                        )
                    except N.Refused as e:
                        if not queueable(e, team, entry):
                            raise
                        why = str(
                            e
                        )  # the box has a slot but not the memory, or the member's share: wait on, out of the
                        _ticket_set(
                            ticket["path"], stuck=time.time()
                        )  # others' way for a few ticks (in_line)
                    else:
                        with contextlib.suppress(OSError):
                            os.unlink(ticket["path"])
                        _turn_taken(  # the member had its turn: the others go first in each round
                            qdir, peer.uid, {e["uid"] for e in team["members"].values()}
                        )
                        return _record_slot(
                            peer, found[0], device, borrowed, dirpath
                        ), borrowed
                now = time.time()
                progress = {
                    "position": None if pos is None else pos + 1,
                    "ahead": None if pos is None else pos,
                    "waiting": len(line),
                    "box_held": box,
                    "box_slots": team["box_slots"],
                    "held": held.get(peer.uid, 0),
                    "slots": entry["slots"],
                    "waited_s": round(now - ticket["since"]),
                    "until": int(ticket["until"]),
                }
                if now >= ticket["until"]:
                    if (
                        held.get(peer.uid, 0) >= entry["slots"]
                    ):  # SEC-2646 N1: what held it at the end, its own cap
                        why = member_full(found[0], held.get(peer.uid, 0))
                    raise refused(
                        f"{why} (waited {progress['waited_s']} s in line)", "slots"
                    )
            if waiting is None:
                time.sleep(QUEUE_TICK_S)
            elif not waiting(progress):
                raise refused("the launch that waited in line is gone", "gone")
    finally:
        with (
            locked(lock),
            contextlib.suppress(OSError),
        ):  # REV-2646 #6: under the lock, as every other ticket write
            os.unlink(ticket["path"])


def queued_rows(
    everyone: bool, uid: int, qdir: str | None = None, lock: str | None = None
) -> list[dict[str, Any]]:
    with locked(lock or SLOT_LOCK):
        tickets = _tickets(qdir)
    return [
        {
            "member": t.get("member"),
            "uid": t["uid"],
            "device": t.get("device"),
            "since": int(t.get("since", 0)),
            "seq": t["seq"],
        }
        for t in sorted(tickets, key=lambda t: t["seq"])
        if everyone or t["uid"] == uid
    ]


def _unit_of(cgroup: str) -> str:
    last = cgroup.rstrip("/").rsplit("/", 1)[-1]
    return last if last.startswith("ios-linux-app-") else ""


def _write_entry(path: str, entry: dict[str, Any], half: str = "") -> None:
    tmp = half or path + ".new"
    with open(tmp, "w") as f:
        json.dump(entry, f)
    os.replace(tmp, path)


def _write_slot(path: str, entry: dict[str, Any]) -> None:
    """(by the worker whose slot it is) The half carries the writer's start time beside its pid: when a writer ended in the middle, its
    pid may be another process's by the time the half is found (_entries)"""
    _write_entry(path, entry, f"{path}.{N.start_time(os.getpid())}.new")


def slot_child(path: str | None, pid: int) -> None:
    if path is None:
        return
    try:
        with open(path) as f:
            e = json.load(f)
        e["child"], e["child_start"] = pid, N.start_time(pid)
        _write_slot(path, e)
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
    lending_off = unbounded(team, peer.uid)
    if lending_off:  # the member sees why its ceiling is its share (root 12-09)
        out["lending_off"] = lending_off
    pressure = pressure_of(peer.uid, time.time())
    borrowed = borrow_line(peer.uid, out["memory_share"])
    if borrowed:
        out["borrowed"] = borrowed
    if pressure is not None:
        if borrowed and not pressure.get("warn"):
            pressure["warn"] = (
                borrowed  # `up` shows this line (memory_pressure) once its device runs
            )
        out["pressure"] = pressure
    try:
        with locked(SLOT_LOCK):
            line_ahead(team, peer.uid)
        check_room(peer, team, name, entry)
    except N.Refused as e:
        out.update(
            free=False, code=e.code, why=str(e), queueable=queueable(e, team, entry)
        )
    out["queued"] = len(
        queued_rows(True, peer.uid)
    )  # launches waiting in line on the box (a count: no member is named)
    return out


def borrow_line(uid: int, share: int, dirpath: str | None = None) -> str:
    """one plain line when the account runs on borrowed memory: its slice holds more than its share, or devices were started past it; ""
    otherwise"""
    started = sum(
        1
        for e in _entries(dirpath)
        if e.get("uid") == uid and e.get("borrowed") is True
    )
    if not over_share(uid) and not started:
        return ""
    what = (
        f"{started} of your devices started past your {share / GIB:.1f} GiB memory share"
        if started
        else f"your account holds more than its {share / GIB:.1f} GiB memory share"
    )
    return (
        f"{what}: they run on borrowed memory, other members' idle memory, which the kernel takes back from you first when they"
        " need it (ending one of your apps if it cannot)"
    )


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
    return {"ok": True, "devices": rows, "queued": queued_rows(everyone, peer.uid)}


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
    team = load_team()  # a personal box says so to anyone, before who may list a team
    if team is None:
        raise refused("this is a personal box: no team", "no-team")
    if not is_admin(peer):
        raise refused("only an administrator may list the team", "permission")
    rows = []
    for name in sorted(team["members"]):
        e = team["members"][name]
        try:
            state = serve_state(pwd.getpwuid(e["uid"]))
        except (KeyError, OSError, subprocess.SubprocessError, N.Refused):
            state = "unknown"  # a member that stopped its own manager does not stop the listing
        rows.append(describe(name, e) | {"held": counts(e["uid"])[0], "serve": state})
    out = {
        "ok": True,
        "box_slots": team["box_slots"],
        "box_held": counts(-1)[1],
        "members": rows,
    }
    lending_off = unbounded(team)
    if lending_off:
        out["lending_off"] = lending_off
    return out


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
    process group, and a timeout kills the whole group and waits for nothing else (a member that stops its own manager or `systemctl`
    cannot stall root's call)."""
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
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.communicate(timeout=1)
        for pipe in (proc.stdout, proc.stderr):  # whoever still holds the other end
            if pipe is not None:
                pipe.close()
        proc.wait()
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
    bus = os.path.join(RUN_USER, str(pw.pw_uid), "bus")
    end = time.monotonic() + seconds
    while not os.path.exists(bus):
        if time.monotonic() > end:
            raise refused(
                f"{pw.pw_name}'s user manager did not start (loginctl enable-linger {pw.pw_name}; systemctl status user@{pw.pw_uid})",
                "manager",
            )
        time.sleep(0.2)


def start_manager(pw: pwd.struct_passwd, seconds: float = 30) -> None:
    """Lingering on, which starts the member's manager. For 10 s after a manager has ended (UserStopDelaySec: `team remove` ends it) logind
    keeps the account's record as closing, and starts nothing when lingering goes on: it is asked again until the manager runs."""
    end = time.monotonic() + seconds
    while True:
        root_run(["/usr/bin/loginctl", "enable-linger", pw.pw_name], 30)
        try:
            return wait_manager(pw, min(2, seconds))
        except N.Refused:
            if time.monotonic() > end:
                raise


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


def leave_number(members: dict[str, Any], pw: pwd.struct_passwd) -> str:
    """Take the member off that had this account's number before it and whose own account is gone (deleted without `team remove`, or
    renamed); -> its name, or "". `team remove` would end by number, so it would end what the new account runs."""
    before = next(
        (n for n, m in members.items() if m["uid"] == pw.pw_uid and n != pw.pw_name), ""
    )
    if not before:
        return ""
    try:
        pwd.getpwnam(before)
    except KeyError:
        del members[before]
        return before
    raise refused(
        f"{pw.pw_name} has the same number ({pw.pw_uid}) as {before}, who is on the team: give {pw.pw_name} a number of its own",
        "exists",
    )


def first_free(used: set[int], lo: int, hi: int, what: str) -> int:
    for n in range(lo, hi + 1):
        if n not in used:
            return n
    raise refused(f"all {hi - lo + 1} {what} are taken: remove a member first", "full")


def not_for_one_owner() -> None:
    """No team on a machine whose disk can show the store to one account only (frostline_store_mode)."""
    try:
        one = store_mode.one_owner()
    except store_mode.BadRecord as error:
        raise refused(str(error), "store") from error
    if one is None:
        return
    try:
        whose = pwd.getpwuid(one.uid).pw_name
    except KeyError:
        whose = f"uid {one.uid}"
    raise refused(
        f"Frostline on this machine is for one account, {whose}: its disk cannot show the store to several. For a team, install on a"
        ' machine whose disk can, or put the store on a file system that this one mounts itself: canon/docs/DEV-BOX.md, "A container"',
        "one-account",
    )


def op_team_add(
    conn: socket.socket | None, peer: PeerLike, req: dict[str, Any], fds: list[int]
) -> dict[str, Any]:
    """Make `name` a member (idempotent), as root: registry, store view, lingering, the serve identity made as the member, its units."""
    not_for_one_owner()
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
        joined = entry is None
        if entry is not None and entry["uid"] != pw.pw_uid:
            raise refused(
                f"{pw.pw_name} is on the team with another uid ({entry['uid']}): remove it first",
                "exists",
            )
        replaced = ""
        if entry is None:
            replaced = leave_number(members, pw)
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
        "member": describe(pw.pw_name, entry)
        | {"pin": pin, "serve": serve_state(pw)}
        | ({"joined": True} if joined else {})
        | ({"replaced": replaced} if replaced else {}),
    }


TASKS_PER_SLOT = 4096  # a launch unit's own TasksMax (runner/launch.py)


def memory_total() -> int:
    with open("/proc/meminfo") as f:
        return int(f.readline().split()[1]) * 1024


def members_cap(mem_total: int) -> int:
    """what all accounts together may hold (user.slice's MemoryMax, and each member's): 90% of the box, the rest is the box's own"""
    return int(0.9 * mem_total)


def slice_limits(
    slots: int, total_slots: int, mem_total: int | None = None
) -> tuple[int, int, int]:
    """(MemoryMax, MemoryLow, TasksMax) of a member's user slice. MemoryLow is its share: 90% of the box by its slots among all members'
    slots, which the kernel reclaims from last (the shares add up to the cap; a member with 0 slots has none). MemoryMax is the cap itself,
    whoever else is a member: a member borrows what the others leave idle, and when they need it back the reclaim at user.slice's own
    ceiling (the same cap) takes it from whoever is over their share. No MemoryHigh: with no swap, memory.high over memory reclaim cannot
    drop only throttles, every process of the slice, the member's core among them (12-08: a core's 30 s watchdog ended all its devices);
    at the ceiling the kernel reclaims and then ends the process oom_score_adj names (OOM_*). Everything the member runs counts, apps and
    ssh included. The slots only count the devices a member's launcher asked for."""
    if mem_total is None:
        mem_total = memory_total()
    cap = members_cap(mem_total)
    low = int(cap * slots / max(1, total_slots, slots)) if slots > 0 else 0
    return cap, low, (max(1, slots) + 1) * TASKS_PER_SLOT


GIB = 1 << 30
CGROUP_USERS = "/sys/fs/cgroup/user.slice"
BUILD_LEASE = os.path.join(
    proto.RUN_DIR, "build.json"
)  # who holds the box's one shared-cache build now (frostline_buildlease.py)
BUILD_LOCK = os.path.join(proto.RUN_DIR, "build.lock")
SLICES_LOCK = os.path.join(
    proto.RUN_DIR, "slices.lock"
)  # one worker at a time makes ceilings (a team operation, the tick, a lease's start or end)
BUILD_CEILING = (
    22 * GIB
)  # a build's slice ceiling: its launch unit gets 20 GiB (the cap of unit_memory_max), 2 GiB are for the rest of the slice
BUILD_NEED = (
    20 * GIB
)  # free memory a build starts on (MEASURED 17.4 GiB peak for a new key, lab 3, 12-01)
CUT_STEP = (
    4 * GIB
)  # the most a ceiling falls in one pass (lab 9, 12-10: one cut of 17 GiB ended a borrower's whole slice, its manager too)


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
    return slice_usage_at(os.path.join(root or CGROUP_USERS, f"user-{uid}.slice"))


def slice_usage_at(base: str) -> int | None:
    """slice_usage of any cgroup directory (user.slice itself: every account's)"""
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


# ---- which process the kernel ends first (DESIGN-mem-borrow) ---------------------------------------------------------------------
# The member's ceiling (member_ceilings) keeps a borrower's memory in its own slice: when owners take theirs back, the kernel ends one
# of the borrower's own processes. Inside a slice, and in the rare case the whole box runs out between two ticks, the kernel picks the
# largest by rss plus oom_score_adj * (the ceiling) / 1000. A device's supervisor gets OOM_DEVICE when it starts (nsd; its processes
# copy it), OOM_BORROWED when it starts past its member's share or the member already holds more than it: an app goes before its own
# core, the user manager (whose units start at 100 or 200) or a box service, a borrower's app before one inside its share. A member
# can raise its own processes' scores, never lower a device's under what nsd gave it.
OOM_DEVICE = 500
OOM_BORROWED = 900


def over_share(uid: int, root: str | None = None) -> bool:
    """the member's slice holds more than its share (what reclaim cannot hand back, over its MemoryLow); False without a share"""
    base = os.path.join(root or CGROUP_USERS, f"user-{uid}.slice")
    low, used = _read_int(os.path.join(base, "memory.low")), slice_usage_at(base)
    return bool(low) and used is not None and used > low


def device_oom_score(uid: int, borrowed: bool, root: str | None = None) -> int:
    return OOM_BORROWED if borrowed or over_share(uid, root) else OOM_DEVICE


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
    """the times the slice sat at its limit: `high` and `max` of memory.events together (a member slice has only a MemoryMax since
    DESIGN-mem-borrow; a box that sets a MemoryHigh by hand counts its hits too)"""
    got = None
    try:
        with open(path) as f:
            for line in f:
                words = line.split()
                if len(words) == 2 and words[0] in ("high", "max"):
                    got = (got or 0) + int(words[1])
    except (OSError, ValueError):
        return None
    return got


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
        return int(rec["ceiling"]) or None
    return None


def build_wait_of(uid: int) -> int:
    """What the member's build lease waits for (0 when it has none or it is granted): counted as used while it waits, so borrowers fall
    to their share for it. It gives the waiter no ceiling: that comes with the grant."""
    try:
        with open(BUILD_LEASE) as f:
            rec = json.load(f)
    except (OSError, ValueError):
        return 0
    if (
        isinstance(rec, dict)
        and rec.get("uid") == uid
        and rec.get("ceiling") == 0
        and type(rec.get("need")) is int
        and _alive(rec.get("pid"), rec.get("start"))
    ):
        return int(rec["need"])
    return 0


def build_note(peer: PeerLike) -> str:
    """what the box's shared-cache build holds now, for PEER's refusal ("" when none runs or waits): that memory comes back when the
    build ends, so the member retries then (a build's lease lasts at most 30 minutes, its wait for memory at most 25). It names the
    builder to an administrator and to the builder itself; any other member is told it is another member's."""
    try:
        with open(BUILD_LEASE) as f:
            rec = json.load(f)
    except (OSError, ValueError):
        return ""
    if not isinstance(rec, dict) or not _alive(rec.get("pid"), rec.get("start")):
        return ""
    who = (
        rec["name"]
        if isinstance(rec.get("name"), str)
        and (rec.get("uid") == peer.uid or is_admin(peer))
        else "another member"
    )
    if type(rec.get("ceiling")) is int and rec["ceiling"]:
        what = f"holds up to {rec['ceiling'] / GIB:.0f} GiB until it ends (a build runs at most 30 minutes)"
    elif type(rec.get("need")) is int:
        what = f"waits for {rec['need'] / GIB:.0f} GiB (at most 25 minutes, then it runs at most 30)"
    else:
        return ""
    return f"{who}'s shared-cache build {what}: that memory comes back when it ends, not as an owner's use."


def devices_of(uid: int, dirpath: str | None = None) -> list[str]:
    """The names of what the account runs now (a chore of the runtime is named as one)."""
    return sorted(
        f"{e.get('device') or 'the default device'}"
        + (" (a background job)" if e.get("device") in INTERNAL_DEVICES else "")
        for e in _entries(dirpath)
        if e.get("uid") == uid
    )


def return_buffer(cap: int) -> int:
    """the room under the members' cap that is never lent: what owners can take back at once, before the next tick lowers a borrower's
    ceiling (an eighth of the cap, 1 to 4 GiB: two devices starting)"""
    return max(GIB, min(4 * GIB, cap // 8))


def working_set(uid: int, root: str | None = None) -> int:
    """what the member's slice holds that the member is using: all of it but the cached files the kernel would drop first (inactive_file).
    Its runtime and app code pages count, so they are never lent to another member."""
    return working_set_at(os.path.join(root or CGROUP_USERS, f"user-{uid}.slice"))


def working_set_at(base: str) -> int:
    """a cgroup's memory.current less its inactive_file"""
    cur = _read_int(os.path.join(base, "memory.current")) or 0
    try:
        with open(os.path.join(base, "memory.stat")) as f:
            inactive = next(
                (
                    int(line.split()[1])
                    for line in f
                    if line.startswith("inactive_file ")
                ),
                0,
            )
    except (OSError, ValueError, IndexError):
        inactive = 0
    return max(0, cur - inactive)


START_WINDOW_S = 120  # a device this young is still growing into what it needs


def starting(
    dirpath: str | None = None, now: float | None = None, per: int = BORROW_NEED
) -> dict[int, int]:
    """Memory each account is about to use: PER (BORROW_NEED for the ceilings) for every device it started in the last START_WINDOW_S
    (from the slot table, so every computation of the ceilings counts it, not only the one at the device's start)."""
    now = time.time() if now is None else now
    out: dict[int, int] = {}
    for e in _entries_read(dirpath):
        since, uid = e.get("since"), e.get("uid")
        if (
            e.get("device") in INTERNAL_DEVICES
            or type(since) is not int
            or type(uid) is not int
        ):
            continue
        if now - since < START_WINDOW_S:
            out[uid] = out.get(uid, 0) + per
    return out


# What an account leaves in shared memory (a tmpfs, SysV segments, semaphores, message queues) stays charged to it after its processes
# end, and with no swap nothing takes it back: memory a member borrowed and turned into that would never return to the others
# install.sh bounds it on a team box (team_tmpfs, the same values); a device has its own SysV namespace.
PROC_KERNEL = "/proc/sys/kernel"
PROC_MOUNTS = "/proc/self/mounts"
RUN_USER = "/run/user"
TEAM_TMPFS_WANTS = (
    "/etc/systemd/system/sysinit.target.wants/frostline-team-tmpfs.service"
)
TEAM_SEM = (
    32000,
    65536,
    500,
    1024,
)  # kernel.sem: 65,536 semaphores in 1,024 arrays box-wide (64 B each: about 4 MiB)
TEAM_MSGMNI = 64  # message queues box-wide
TEAM_MSGMNB = 16384  # bytes a queue holds, and so messages (each about 64 B of kernel memory): about 1 MiB a queue, 70 MiB for all
SHARED_TMPFS = (
    GIB,
    65536,
)  # what every tmpfs anyone may write in holds at most (bytes, files)
RUNTIME_TMPFS = (512 << 20, 16384)  # each member's /run/user/UID


def _tmpfs_over(path: str, bound: tuple[int, int]) -> bool:
    """over BOUND (bytes, files), or with no limit at all: size=0 / nr_inodes=0 (and a ramfs) report 0"""
    st = os.statvfs(path)
    return (
        st.f_blocks == 0
        or st.f_files == 0
        or st.f_blocks * st.f_frsize > bound[0]
        or st.f_files > bound[1]
    )


def unbounded(team: dict[str, Any], viewer: int | None = None) -> str | None:
    """What install.sh's team bounds leave open now, or None when they all hold: SysV segments end with their last process, few
    semaphores and message queues, the boot unit, and every tmpfs anyone may write in and each member's runtime folder within
    its bound in force now (a remount the kernel refused because the tmpfs held more is the box's to fix). A box made a team box
    without the installer (`team box`), or whose bounds were taken away, lends nothing past a share.
    VIEWER: the member the text is for; another member's runtime folder is not named to it."""
    try:
        values = {}
        for name in ("shm_rmid_forced", "sem", "msgmni", "msgmnb"):
            with open(os.path.join(PROC_KERNEL, name)) as f:
                values[name] = [int(x) for x in f.read().split()]
        if values["shm_rmid_forced"] != [1]:
            return "kernel.shm_rmid_forced is not 1"
        sem = values["sem"]
        if len(sem) != 4 or sem[1] > TEAM_SEM[1] or sem[3] > TEAM_SEM[3]:
            return f"kernel.sem is {' '.join(map(str, sem))}"
        if values["msgmni"][0] > TEAM_MSGMNI or values["msgmnb"][0] > TEAM_MSGMNB:
            return "kernel.msgmni or kernel.msgmnb is over its bound"
        if not os.path.exists(TEAM_TMPFS_WANTS):
            return "frostline-team-tmpfs.service is not enabled"
        with open(PROC_MOUNTS) as f:
            mounts = [line.split() for line in f]
        for fields in mounts:
            if len(fields) < 3 or fields[2] not in ("tmpfs", "ramfs"):
                continue
            path = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), fields[1])
            if path.startswith(RUN_USER + "/"):
                continue
            try:  # a mount that went away since the list was read (a unit's credentials) is no tmpfs to bound
                if not os.stat(path).st_mode & 0o002 or not _tmpfs_over(
                    path, SHARED_TMPFS
                ):
                    continue
            except FileNotFoundError:
                continue
            return f"{path} has no bound or holds more than 1 GiB or 65,536 files"
        for m in team.get("members", {}).values():
            path = os.path.join(RUN_USER, str(m["uid"]))
            try:  # a member's folder goes when its manager ends (`team remove`)
                if not os.path.ismount(path) or not _tmpfs_over(path, RUNTIME_TMPFS):
                    continue
                problem = "has no bound or holds more than 512 MiB or 16,384 files"
            except FileNotFoundError:
                continue
            except (
                OSError
            ) as e:  # its own words: an OSError names the path (SEC-2425-r3 nit-1)
                problem = f"could not be read ({e.strerror})"
            who = (
                path
                if viewer in (None, m["uid"])
                else "another member's runtime folder"
            )
            return f"{who} {problem}"
    except (OSError, ValueError, IndexError) as e:
        return f"the bounds could not be read ({e})"
    return None


def member_ceilings(
    team: dict[str, Any],
    mem_total: int | None = None,
    reserve: dict[int, int] | None = None,
    raw: dict[str, tuple[int, int, int]] | None = None,
) -> dict[str, tuple[int, int, int]]:
    """Every member's (MemoryMax, MemoryLow, TasksMax) now. MemoryLow is its share (slice_limits). The memory lent is what is free under the
    members' cap now (the cap less the return buffer less every member's working set), split once among the members that use memory (a
    working set over half their share; all when none does) by their slots: a member's ceiling is the larger of its share and its working set plus its part. When owners use more, the free part goes negative and
    the shortfall is taken from the members over their share, in proportion to how far over they are: their ceilings fall under what they
    hold, and the kernel reclaims, then ends one of THEIR processes, in their own slice (no swap: anonymous memory past a ceiling ends a
    process). Nothing a member does to its own processes' scores moves that. A ceiling is never lower than the share: what runs inside its
    share is never ended by a ceiling. What a member holds inside its share (its memory.current up to the share, cold cache included) is
    counted as used, never lent. RESERVE (default: starting()): memory a member is about to use, counted as used. A build lease's
    ceiling is its holder's while it lives: counted as used and never cut. What accounts that are not members hold under user.slice
    is not free either. No ceiling is under 1 GiB (a paused member's manager and ssh session stay). Nothing is lent while the team
    bounds are not in force (unbounded): every ceiling is then its share, as fair_shares makes them.
    A ceiling falls in steps (root 12-10, lab 9 b1: one cut from 22.4 to 5.6 GiB ended 55 processes, the member's manager among them):
    at most CUT_STEP a pass, and never under what the member uses (its working set) plus GROW_ROOM. The kernel then reclaims only
    cache from a cut member; anonymous memory past that floor is ended by user.slice's cap, where a borrowed device's OOM score
    (OOM_BORROWED) goes first, one device unit at a time. A build that waits takes only what is free (borrowers' cache past the floor
    among it), never a cut: when that is not enough, the build waits for room (frostline_buildlease). RAW, when given, gets every
    ceiling before the floor: what an idle owner's cache could still give (reclaim_for_cuts)."""
    if mem_total is None:
        mem_total = memory_total()
    cap = members_cap(mem_total)
    members = team["members"]
    total = sum(m["slots"] for m in members.values())
    limits = {
        name: slice_limits(m["slots"], total, mem_total) for name, m in members.items()
    }
    if unbounded(team):  # not even a build lease lends then (SEC-2425-r3 MED-1)
        return {
            name: (max(low, GIB), low, tasks)
            for name, (_, low, tasks) in limits.items()
        }
    if reserve is None:
        reserve = starting()
    held = {name: working_set(m["uid"]) for name, m in members.items()}
    ws = {name: held[name] + reserve.get(m["uid"], 0) for name, m in members.items()}
    # a build lease's room is its holder's while it lives: counted as used, never cut
    lease = {name: build_lease_of(m["uid"]) or 0 for name, m in members.items()}
    # what a member holds inside its share is its own, cold cache included: lent, it is reclaimed from the owner under its low when a
    # borrower fills user.slice (lab 12-10, DESIGN-team-mem §7). Cache past the share is still lent: the kernel drops it first
    inside = {
        name: min(
            _read_int(
                os.path.join(CGROUP_USERS, f"user-{m['uid']}.slice", "memory.current")
            )
            or 0,
            limits[name][1],
        )
        for name, m in members.items()
    }
    used = {name: max(ws[name], inside[name], lease[name]) for name in members}
    # a build that waits for its memory: what it needs is not free for anyone else (its holder's ceiling is not raised for it)
    waiting = {
        name: max(0, build_wait_of(m["uid"]) - used[name])
        for name, m in members.items()
    }
    # what other accounts hold under user.slice (an administrator, root's ssh sessions) is not free either
    others = max(0, working_set_at(CGROUP_USERS) - sum(held.values()))
    free = cap - return_buffer(cap) - others - sum(used.values())
    # root 12-10 (a): what a waiting build takes is what is free, never a cut of a borrower: the build waits for the rest
    free -= min(sum(waiting.values()), max(0, free))
    over = {
        name: 0
        if lease[name] or ws[name] <= GIB
        else max(0, ws[name] - limits[name][1])
        for name in members
    }
    # the free part goes to the members that are using memory (over half their share), by slots; a quiet member has its share
    pressing = {n for n in members if ws[n] > limits[n][1] // 2} or set(members)
    weight = {n: max(1, members[n]["slots"]) if n in pressing else 0 for n in members}
    out = {}
    for name in members:
        _, low, tasks = limits[name]
        if free >= 0:
            mem = used[name] + free * weight[name] // sum(weight.values())
        elif over[name]:
            mem = ws[name] + free * over[name] // sum(
                over.values()
            )  # rounds the cut up: never more than is there
        else:
            mem = low
        mem = max(min(max(mem, low, GIB), cap), lease[name])
        if raw is not None:
            raw[name] = (mem, low, tasks)
        now = slice_ceiling(members[name]["uid"])
        if (
            now is not None and mem < now
        ):  # root 12-10 (b): a ceiling falls in steps, never under what the member uses
            mem = max(mem, min(now, max(now - CUT_STEP, held[name] + GROW_ROOM)))
        out[name] = (mem, low, tasks)
    return out


APPLY_SLACK = (
    64 << 20
)  # a ceiling or share within this of the one in force is left (the kernel rounds them to a page)


def _close(now: int | None, want: int) -> bool:
    return now is not None and abs(now - want) < APPLY_SLACK


def apply_slice(uid: int, name: str, mem: int, low: int, tasks: int) -> bool:
    """Put the member's ceiling and share in force (systemd keeps them over a reboot; a team box's boot unit runs fair-shares before any
    account starts, SEC-2425-r4 LOW-2), unless the slice already has them: the tick asks every 30 s. True when it changed them."""
    base = os.path.join(CGROUP_USERS, f"user-{uid}.slice")
    if (
        _close(_read_int(os.path.join(base, "memory.max")), mem)
        and _close(_read_int(os.path.join(base, "memory.low")), low)
        and _read_int(os.path.join(base, "pids.max")) == tasks
        and os.path.exists(os.path.join(base, "memory.high"))
        and _read_int(os.path.join(base, "memory.high")) is None
    ):
        return False
    done = root_run(
        [
            "/usr/bin/systemctl",
            "set-property",
            f"user-{uid}.slice",
            f"MemoryMax={mem}",
            "MemoryHigh=infinity",
            f"MemoryLow={low}",
            f"TasksMax={tasks}",
        ],
        60,
    )
    if done.returncode:
        raise refused(f"limiting {name}'s slice failed: {_last(done)}", "slice")
    return True


def apply_users_slice(team: dict[str, Any] | None) -> None:
    """user.slice, every account's: MemoryMax the members' cap (a build lease's ceiling while one runs past it), so the box's own services
    keep the rest whatever the accounts do; MemoryLow the members' shares together, so a reclaim of the whole box (its services grew)
    honours them. No MemoryHigh: its throttling stalls everything under it, the members' cores among them. A box with no member has
    neither. Left alone when it already has them."""
    members = list(team["members"].values()) if team else []
    if team and members:
        box = memory_total()
        total = sum(m["slots"] for m in members)
        leases = (
            [] if unbounded(team) else [build_lease_of(m["uid"]) or 0 for m in members]
        )
        mem = max([members_cap(box), *leases])
        low = sum(slice_limits(m["slots"], total, box)[1] for m in members)
        now_max, now_low = (
            _read_int(os.path.join(CGROUP_USERS, "memory.max")),
            _read_int(os.path.join(CGROUP_USERS, "memory.low")),
        )
        if _close(now_max, mem) and _close(now_low, low):
            return
        props = [f"MemoryMax={mem}", f"MemoryLow={low}"]
    else:
        props = ["MemoryMax=infinity", "MemoryLow=0"]
    done = root_run(["/usr/bin/systemctl", "set-property", "user.slice", *props], 60)
    if done.returncode:
        raise refused(f"limiting user.slice failed: {_last(done)}", "slice")


RUNTIME_DIR_OPTS = "size=512M,nr_inodes=16384"  # a member's /run/user/UID (install.sh writes the same into logind.conf.d)


def cap_runtime_dir(uid: int) -> None:
    """A new member's runtime folder holds at most 512 MiB and 16k files (SEC-2425-r2 HIGH-1: what a tmpfs holds stays charged to its
    account after its processes end). logind sizes the folders it makes after it read install.sh's setting at its start; a member
    added before that gets it here, once (a remount that does not fit what the folder holds is refused by the kernel and logged)."""
    path = f"/run/user/{uid}"
    if os.path.ismount(path):
        done = root_run(
            ["/usr/bin/mount", "-o", f"remount,{RUNTIME_DIR_OPTS}", path], 30
        )
        if done.returncode:
            print(f"frostline-nsd: {path}: {_last(done)}", file=sys.stderr, flush=True)


MANAGER_MIN = (
    256 << 20
)  # the member's user manager, so its core (MemoryMin=256M in its unit) keeps its pages at the member's ceiling


# where `systemctl set-property` keeps a unit's persistent property: ours is this one file, and only it is removed (SEC-2510-12 LOW-2: an
# administrator's own drop-ins for the manager stay)
SYSTEMD_CONTROL = "/etc/systemd/system.control"


def _manager_dropin(uid: int) -> str:
    return os.path.join(SYSTEMD_CONTROL, f"user@{uid}.service.d", "50-MemoryMin.conf")


def _a_member(uid: int) -> bool:
    team = load_team()
    return team is not None and any(m["uid"] == uid for m in team["members"].values())


def protect_manager(uid: int) -> None:
    """The member's user manager gets MemoryMin (DESIGN-team-mem §3 A): when the member's own slice is at its ceiling, the kernel reclaims
    and ends the member's processes under it, and a child's protection there is what the child itself sets. With it, the core's own
    MemoryMin holds: its pages are never reclaimed and its watchdog keeps answering while the member's apps are. It reserves nothing
    box-wide: the member's slice has no MemoryMin, so a reclaim of user.slice or the box gives the manager none. Persistent (systemd
    keeps it over a reboot); end_member and fair_shares take it off (unprotect_manager), and the service's next pass over the slices
    puts it back. Only for an account the registry names as a member, before and after: a `team remove` that lands while it runs (a
    `team sync` or a tick working from what it read earlier) leaves no protection on the account it removed. A
    failure is logged: it leaves the member's core as it was before, not another's. Our persistent drop-in already there is enough: a
    manager that is not running (no memory.min to read) gets it when it starts, and the pass makes no systemctl call for it
    """
    base = os.path.join(CGROUP_USERS, f"user-{uid}.slice", f"user@{uid}.service")
    if (
        _read_int(os.path.join(base, "memory.min")) == MANAGER_MIN
        or os.path.isfile(_manager_dropin(uid))
        or not _a_member(uid)
    ):
        return
    done = root_run(
        [
            "/usr/bin/systemctl",
            "set-property",
            f"user@{uid}.service",
            f"MemoryMin={MANAGER_MIN}",
        ],
        60,
    )
    if done.returncode:
        print(
            f"frostline-nsd: protecting user@{uid}.service: {_last(done)}",
            file=sys.stderr,
            flush=True,
        )
    if not _a_member(uid):
        unprotect_manager(uid)


def unprotect_manager(uid: int) -> None:
    unprotect_managers([uid])


def unprotect_managers(uids: list[int]) -> None:
    """protect_manager undone: its one drop-in removed (never another of the manager's: an administrator's stay), then the live value,
    for a manager still running, set for this boot only (it goes with the next reboot, and a new protect_manager writes over it). One
    daemon-reload for all of UIDS."""
    for uid in uids:
        try:
            os.unlink(_manager_dropin(uid))
        except FileNotFoundError:
            pass
    root_run(["/usr/bin/systemctl", "daemon-reload"], 60)
    for uid in uids:
        root_run(
            [
                "/usr/bin/systemctl",
                "set-property",
                "--runtime",
                f"user@{uid}.service",
                "MemoryMin=0",
            ],
            60,
        )


def fair_shares() -> None:
    """Every member's ceiling back to its share (at least 1 GiB) and user.slice without a cap or protection: what a kit that does not lend
    memory expects to find. The installer runs it before it activates such a kit, and the service's unit when the service ends by a
    failure (a stalled service missed its watchdog), and a team box's boot unit before any account starts (SEC-2425-r4 LOW-2: a raised
    ceiling is a persistent systemd property); a service stopped cleanly is followed by one that makes the ceilings again.
    Borrowed work past a share is ended by the kernel, in its member's own slice. A granted build lease keeps its ceiling, unless the
    team bounds do not hold."""
    with locked(SLICES_LOCK):
        team = load_team()
        if not team or not team.get("members"):
            return
        honoured = unbounded(team) is None
        box = memory_total()
        total = sum(m["slots"] for m in team["members"].values())
        for name, m in team["members"].items():
            _, low, tasks = slice_limits(m["slots"], total, box)
            try:
                apply_slice(
                    m["uid"],
                    name,
                    max(low, GIB, (build_lease_of(m["uid"]) or 0) if honoured else 0),
                    low,
                    tasks,
                )
            except N.Refused as e:
                print(f"frostline-nsd: fair shares: {e}", file=sys.stderr, flush=True)
        try:  # REV-2510-12 N9: a kit that does not lend knows no manager protection either
            unprotect_managers([m["uid"] for m in team["members"].values()])
        except (N.Refused, OSError) as e:
            print(f"frostline-nsd: fair shares: {e}", file=sys.stderr, flush=True)
        root_run(
            [
                "/usr/bin/systemctl",
                "set-property",
                "user.slice",
                "MemoryMax=infinity",
                "MemoryLow=0",
            ],
            60,
        )


# REV-SEC-2532 M1 (root 12-10): what an idle owner holds inside its share is counted as used (F3), cold cache included, and nothing
# reclaims that cache while the member does nothing. A `team sync` after a kit switch, or one big read, can then cut a borrower under
# what it holds and end its processes. Before a borrower's ceiling falls under what it needs, the idle owners' cache goes first:
# memory.reclaim on their slices (no swap: cached files only), no more than the cut needs, and no more than RECLAIM_PASS a pass. An
# owner with a device up, or a build lease, keeps its cache: that protection is F3's purpose.
RECLAIM_PASS = 4 * GIB
PROC_MEMINFO = "/proc/meminfo"


def _reclaim(base: str, amount: int) -> None:
    """Ask the kernel to reclaim AMOUNT bytes from the cgroup BASE, cached files only (swappiness=0; a kernel without that key is asked
    plainly only when the box has no swap, where reclaim can take nothing else). EAGAIN, less reclaimed than asked, is no error."""
    fd = os.open(
        os.path.join(base, "memory.reclaim"), os.O_WRONLY | os.O_NOFOLLOW | os.O_CLOEXEC
    )
    try:
        try:
            os.write(fd, f"{amount} swappiness=0".encode())
        except OSError as e:
            if e.errno == errno.EAGAIN:
                return
            if e.errno != errno.EINVAL or _swap_total():
                raise
            with contextlib.suppress(BlockingIOError):
                os.write(fd, str(amount).encode())
    finally:
        os.close(fd)


def _swap_total() -> int:
    """SwapTotal of /proc/meminfo in bytes (unknown counts as swap: then nothing is reclaimed without swappiness=0)"""
    try:
        with open(PROC_MEMINFO) as f:
            return next(
                int(line.split()[1]) << 10
                for line in f
                if line.startswith("SwapTotal:")
            )
    except (OSError, ValueError, IndexError, StopIteration):
        return 1


def reclaim_for_cuts(
    team: dict[str, Any],
    want: dict[str, tuple[int, int, int]],
    dirpath: str | None = None,
) -> dict[str, int]:
    """Reclaim the idle owners' cache that would cut a borrower (M1 above). A cut is a borrower's ceiling (over its share now) that
    WANT lowers under what it needs: its working set plus GROW_ROOM, never more than it has now. The cuts' sum, bounded by RECLAIM_PASS
    and by the idle owners' cache inside their shares, is taken from those owners in proportion to that cache (and with it any cache
    past a share, which the kernel drops first anyway and which helps nobody's ceiling). Idle: no device of its own up, no build lease,
    not cut itself. Returns the bytes each owner gave back (measured); a failed write is logged, and the ceilings then fall as they would
    have. The caller holds SLICES_LOCK."""
    members = team["members"]
    need, cut = 0, []
    for name, m in members.items():
        now, mem = slice_ceiling(m["uid"]), want[name][0]
        if now is None or mem >= now - APPLY_SLACK:
            continue  # its ceiling does not fall (a ceiling never falls under the share: one that falls was lent)
        keep = min(now, working_set(m["uid"]) + GROW_ROOM)
        if keep > mem:
            need, cut = need + keep - mem, [*cut, name]
    if not need:
        return {}
    busy = {
        e.get("uid")
        for e in _entries_read(dirpath)
        if e.get("device") not in INTERNAL_DEVICES
    }
    cache: dict[str, tuple[int, int]] = {}
    for name, m in members.items():
        if name in cut or m["uid"] in busy or build_lease_of(m["uid"]):
            continue
        base = os.path.join(CGROUP_USERS, f"user-{m['uid']}.slice")
        cur, low = _read_int(os.path.join(base, "memory.current")) or 0, want[name][1]
        inside = min(cur, low) - working_set_at(base)
        if inside > APPLY_SLACK:
            cache[name] = (inside, max(0, cur - low))
    total = sum(c for c, _ in cache.values())
    goal = min(need, total, RECLAIM_PASS)
    if goal <= 0:
        return {}
    gave: dict[str, int] = {}
    for name, (inside, past) in cache.items():
        base = os.path.join(CGROUP_USERS, f"user-{members[name]['uid']}.slice")
        before = _read_int(os.path.join(base, "memory.current")) or 0
        try:
            _reclaim(base, goal * inside // total + past)
        except OSError as e:
            print(
                f"frostline-nsd: slices: reclaiming {name}'s idle cache failed: {e}",
                file=sys.stderr,
                flush=True,
            )
        gave[name] = max(
            0, before - (_read_int(os.path.join(base, "memory.current")) or before)
        )
    mib = 1 << 20
    print(
        f"frostline-nsd: slices: reclaimed {sum(gave.values()) // mib} MiB of idle members' cache"
        f" ({', '.join(f'{n} {g // mib} MiB' for n, g in sorted(gave.items()))}) before cutting {', '.join(cut)}:"
        f" the cut needed {need // mib} MiB, a pass takes at most {RECLAIM_PASS // mib} MiB",
        file=sys.stderr,
        flush=True,
    )
    return gave


def apply_slices(team: dict[str, Any] | None) -> None:
    """every member's ceiling and share, then user.slice's (the caller holds SLICES_LOCK); a failure is logged and the next tick tries
    again. Ceilings that fall go first, so a member's raised one never meets another's not yet lowered."""
    if team is None:
        return
    # a worker whose service has ended (a restart: KillMode=process keeps it, a rollback among them) only lowers: the service that runs
    # now makes the ceilings, and it may be a kit that does not lend
    retired = N.orphaned()
    raw: dict[str, tuple[int, int, int]] = {}
    want = member_ceilings(team, raw=raw)
    # the cuts an idle owner's cache can spare a borrower are the ones before the step floor: that floor holds a cut back, it frees nothing
    if not retired and not unbounded(team) and reclaim_for_cuts(team, raw or want):
        raw = {}
        want = member_ceilings(
            team, raw=raw
        )  # what the idle owners gave back is free again
    order = sorted(
        want.items(),
        key=lambda kv: kv[1][0] - (slice_ceiling(team["members"][kv[0]]["uid"]) or 0),
    )
    changed = False
    for name, (mem, low, tasks) in order:
        uid = team["members"][name]["uid"]
        if retired:
            now = slice_ceiling(uid)
            mem = mem if now is None else min(mem, now)
        try:
            moved = apply_slice(uid, name, mem, low, tasks)
        except N.Refused as e:
            print(f"frostline-nsd: slices: {e}", file=sys.stderr, flush=True)
            continue
        changed = moved or changed
        if moved and name in raw and raw[name][0] < mem - APPLY_SLACK:
            print(
                f"frostline-nsd: slices: {name}'s ceiling falls to {mem / GIB:.2f} GiB, not {raw[name][0] / GIB:.2f} GiB: a ceiling falls"
                f" at most {CUT_STEP // GIB} GiB a pass and stays {GROW_ROOM // GIB} GiB over what {name} uses"
                f" ({working_set(uid) / GIB:.2f} GiB)",
                file=sys.stderr,
                flush=True,
            )
    why = unbounded(team) if changed else None
    if why:  # the journal says why the ceilings are shares (REV-2425-r8 LOW-2)
        print(
            f"frostline-nsd: slices: nothing is lent: {why}",
            file=sys.stderr,
            flush=True,
        )
    if retired:
        return
    for m in team[
        "members"
    ].values():  # back after fair_shares took it off (a boot, a failed service): a read when it is there
        try:
            protect_manager(m["uid"])
        except N.Refused as e:
            print(f"frostline-nsd: slices: {e}", file=sys.stderr, flush=True)
    try:
        apply_users_slice(team)
    except N.Refused as e:
        print(f"frostline-nsd: slices: {e}", file=sys.stderr, flush=True)


def reapply_slices(wait: bool = True) -> bool:
    """Every member's ceiling again: a share depends on everyone's slots, and a ceiling on what everyone holds now, so it is made again
    whenever a member joins, leaves or changes, a build lease starts or ends, a device is about to start (its slot, just written, counts
    as used: a borrower's ceiling falls before the device needs the memory) and at every tick of the service. WAIT False:
    when another worker is making them now, return False at once (a tick does not queue behind one that is slow)."""
    with locked(SLICES_LOCK, wait) as got:
        if got:
            apply_slices(load_team())
        return got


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
    """The service's tick: a build lease whose holder died without giving it back, and on a team box every ceiling again (they follow
    what the members hold)."""
    stale = drop_stale_lease()
    if force or stale or limits_due():
        reapply_slices(wait=False)


GROW_ROOM = (
    2 << 30
)  # a member this close to its ceiling has the ceilings made again at once (FAST_S), when there is more to lend


def ceiling_short(mem_total: int | None = None) -> bool:
    """Whether a member is within GROW_ROOM of its ceiling while the ceilings now would give it more, or user.slice is within the return
    buffer of its cap while a ceiling should fall: the service then makes them again at once instead of at its next tick. A ceiling follows use only at a tick, and an app that grows fast (lab 8, 12-08: an anonymous
    allocation of 512 MiB/s) reached the ceiling set at the last one and was ended with two thirds of the box idle. Reads only."""
    try:
        team = load_team()
    except N.Refused:
        return False
    if not team or not team.get("members"):
        return False
    want = member_ceilings(team, mem_total)
    cap = members_cap(mem_total if mem_total is not None else memory_total())
    # owners taking their memory back while user.slice nears its cap: a borrower's ceiling falls now, not at the next tick (at the cap
    # the kernel would pick one process across all accounts)
    near_cap = working_set_at(CGROUP_USERS) > cap - return_buffer(cap)
    for name, m in team["members"].items():
        base = os.path.join(CGROUP_USERS, f"user-{m['uid']}.slice")
        now = _read_int(os.path.join(base, "memory.max"))
        if now is None:
            continue
        # the working set: a slice full of cold cache is not about to be ended, the kernel drops that cache first
        if now - working_set_at(base) < GROW_ROOM and want[name][0] > now + APPLY_SLACK:
            return True
        if near_cap and want[name][0] < now - APPLY_SLACK:
            return True
    return False


def limits_due() -> bool:
    try:
        return is_team_box()
    except N.Refused:  # a registry that cannot be trusted stops everything but hello
        return False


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
            "--setenv=FROSTLINE_FIRST_START_YIELDS=1",  # to the member's own `up` (frostline_core.first_start_yields)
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
    start_manager(pw)
    cap_runtime_dir(pw.pw_uid)
    protect_manager(pw.pw_uid)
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
    force, wait = bool(req.get("force")), req.get("wait", True)
    if type(wait) is not bool:
        raise refused("wait is true or false", "bad-request")
    # REV-SEC-2532 L3: a team sync holds the lock while it attaches a member's store view (up to 300 s a member). Asked with wait false,
    # a held lock is refused at once, so the command can say it waits before it asks again (with wait true)
    with locked(TEAM_LOCK, wait) as got:
        if not got:
            raise refused(
                "a team change holds the team lock (a team sync keeps it while it attaches a member's store view, up to 300 s a member)",
                "team-busy",
            )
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
    withdrawn = withdraw_invites(entry["uid"])  # the core that keeps them ends next
    problems = end_member(entry["uid"], name)
    return {
        "ok": True,
        "removed": name,
        "ended": {"devices": held},
        "invites": "withdrawn" if withdrawn else "kept",
        "problems": problems,
    }


def withdraw_invites(uid: int) -> bool:
    """The account's unused invites, withdrawn by its own core, which keeps them, while that still runs. Never a reason to end less of the
    account, nor a problem of the removal: `team add` withdraws them too when the account joins again. -> whether the core said it did"""
    try:
        pw = pwd.getpwuid(uid)
        runs = systemctl_user(
            pw, "is-active", "--quiet", "frostline-core.service", timeout=5
        )
        if runs.returncode:
            return False
        done = in_user_manager(pw, [front(), "_team-enroll", "revoke", "all"], 5)
        return done.returncode == 0
    except (N.Refused, OSError, subprocess.SubprocessError, KeyError):
        return False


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

    with locked(
        SLOT_LOCK
    ):  # _entries tidies the table: under the lock, so another member's slot being written is not taken
        for e in _entries():
            if e.get("uid") == uid:
                kill_pid(e.get("child"), e.get("child_start"))
                kill_pid(e.get("pid"), e.get("start"))
                release_slot(e.get("path"))
    step(
        "stop the user manager",
        lambda: root_run(["/usr/bin/systemctl", "stop", f"user@{uid}.service"], 90),
    )
    step("remove the user manager's protection", lambda: unprotect_manager(uid))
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
    step("drop the namespace service's folder for it", lambda: _drop_account_dir(uid))

    def detach_view() -> None:
        done = root_run(
            [
                "/usr/bin/python3",
                "-B",
                os.path.join(N.HERE, "frostline_store.py"),
                "detach",
                "--uid",
                str(uid),
                "--for-good",
            ],
            60,
        )
        if done.returncode:
            raise refused(_last(done), "store")

    step("detach the store view", detach_view)
    step(
        "stop and disable the store view's boot unit",
        lambda: root_run(
            [
                "/usr/bin/systemctl",
                "disable",
                "--now",
                f"frostline-store@{uid}.service",
            ],
            60,
        ),
    )
    step("remove the store view's boot unit", lambda: _drop_store_unit(uid))
    step(
        "remove the slice limits",
        lambda: root_run(["/usr/bin/systemctl", "revert", f"user-{uid}.slice"], 60),
    )
    step(
        "turn lingering off",
        lambda: root_run(["/usr/bin/loginctl", "disable-linger", str(uid)], 30),
    )
    step("share the slices again", reapply_slices)
    step("drop the emptied drop-in folders", lambda: _drop_dropins(uid))
    step("delete the forward rules of its ended lease workers", _sweep_forwards)
    step(
        "check what is left",
        lambda: problems.extend(
            f"left: {what}" for what in member_leftovers(uid, name)
        ),
    )
    return problems


LINGER_DIR = "/var/lib/systemd/linger"  # logind's lingering: one file per account name
RUNTIME_CONTROL = "/run/systemd/system.control"  # `systemctl set-property --runtime` (gone at the next boot)
SYSTEM_UNITS = "/etc/systemd/system"
PROC = "/proc"


def _sweep_forwards() -> None:
    """the forward rules whose lease worker is gone (the slot kills above ended the member's): the guard's own repair, which the
    namespace service's next tick would also run, now, so the check below sees what is really left"""
    if N.forwards_guarded():
        import frostline_forward_lease as FL

        FL.Firewall().guard_up()


def _uid_processes(uid: int) -> list[int]:
    """every process whose real, effective, saved or file-system uid is UID, read from /proc by number (never by name or pattern):
    one outside the member's slice too, such as a namespace-service fork that switched to the member"""
    pids: list[int] = []
    with contextlib.suppress(OSError):
        for entry in os.listdir(PROC):
            if not entry.isdigit():
                continue
            with contextlib.suppress(OSError, ValueError):
                with open(os.path.join(PROC, entry, "status")) as f:
                    for line in f:
                        if line.startswith("Uid:"):
                            if uid in {int(x) for x in line.split()[1:5]}:
                                pids.append(int(entry))
                            break
    return sorted(pids)


def _member_dropin_dirs(uid: int) -> list[str]:
    return [
        os.path.join(top, unit)
        for top in (SYSTEMD_CONTROL, RUNTIME_CONTROL)
        for unit in (f"user-{uid}.slice.d", f"user@{uid}.service.d")
    ]


STORE_UNIT_HEAD = "# Frostline: the account's read-only view of the shared store"  # frostline_store.UNIT_TEXT's first line


def _manager_runs(uid: int) -> bool:
    """the member's user manager still has a process: its cgroup says populated. A folder systemd left empty after the stop is no
    manager; a cgroup that cannot be read counts as running, so its protection stays and the check names it"""
    events = os.path.join(
        CGROUP_USERS, f"user-{uid}.slice", f"user@{uid}.service", "cgroup.events"
    )
    try:
        with open(events) as f:
            return any(line.split() == ["populated", "1"] for line in f)
    except FileNotFoundError:
        return False
    except OSError:
        return True


def _drop_dropins(uid: int) -> None:
    """unprotect_manager's runtime value, once the manager is gone (it was set for a manager that might still run), then the
    member's drop-in folders that removal emptied (an administrator's own drop-in keeps its folder)"""
    runtime = os.path.join(
        RUNTIME_CONTROL, f"user@{uid}.service.d", os.path.basename(_manager_dropin(uid))
    )
    if not _manager_runs(uid) and os.path.lexists(runtime):
        os.unlink(runtime)
        root_run(["/usr/bin/systemctl", "daemon-reload"], 60)
    for d in _member_dropin_dirs(uid):
        with contextlib.suppress(FileNotFoundError, OSError):
            os.rmdir(d)  # only when empty


def _drop_store_unit(uid: int) -> None:
    """the store view's boot unit file that attach wrote for the account (only ours: a regular file, read without following a
    link, whose first line is attach's)"""
    unit = os.path.join(SYSTEM_UNITS, f"frostline-store@{uid}.service")
    try:
        fd = os.open(unit, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        return
    try:
        ours = (
            stat.S_ISREG(os.fstat(fd).st_mode)
            and os.read(fd, len(STORE_UNIT_HEAD)).decode(errors="replace")
            == STORE_UNIT_HEAD
        )
    finally:
        os.close(fd)
    if ours:
        os.unlink(unit)
        root_run(["/usr/bin/systemctl", "daemon-reload"], 60)


def _drop_account_dir(uid: int) -> None:
    """the namespace service's folders for the account (its folder with the service's own files, forget made it, and its supervisors/
    folder; its slot and stand-in folders): a member no longer has them. Folders are only rmdir'd: one that holds anything else stays,
    and member_leftovers names it. A walk that its kill does not end still holds the walk files: all of them stay with it"""
    d = N.account_dir(uid)
    for path in N.account_files(uid) if N.held_walk(uid) is None else []:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(path)
    # the records of processes the removal ended: a supervise's or stand-in's file is named by its pid. One whose pid is no
    # longer a process of this uid is stale (removed); a plain file only, never a link or a folder
    live = {str(p) for p in _uid_processes(uid)}
    for folder in (
        os.path.join(d, "supervisors"),
        os.path.join(N.STANDIN_DIR, str(uid)),
    ):
        with contextlib.suppress(OSError):
            for entry in os.scandir(folder):
                if (
                    entry.name.isdigit()
                    and entry.name not in live
                    and entry.is_file(follow_symlinks=False)
                ):
                    with contextlib.suppress(FileNotFoundError):
                        os.unlink(entry.path)
    for folder in (
        os.path.join(d, "supervisors"),
        d,
        os.path.join(SLOTS_DIR, str(uid)),
        os.path.join(N.STANDIN_DIR, str(uid)),
    ):
        with contextlib.suppress(OSError):
            os.rmdir(folder)
    for path in _member_run_files(
        uid
    ):  # its build turn, boost and pressure files: plain files only, never a link
        with contextlib.suppress(OSError):
            if stat.S_ISREG(os.lstat(path).st_mode):
                os.unlink(path)


def _member_run_files(uid: int) -> list[str]:
    """the namespace service's per-account files besides its folders: its shared-cache build turn, its boost lock and stamp, and
    its pressure record"""
    return [
        os.path.join(os.path.dirname(BUILD_LOCK), "build.q", str(uid)),
        os.path.join(BOOST_DIR, f"uid-{uid}"),
        os.path.join(BOOST_DIR, f"held-{uid}"),
        os.path.join(PRESSURE_DIR, f"{uid}.json"),
    ]


def member_leftovers(uid: int, name: str) -> list[str]:
    """What end_member leaves of a removed member, read back from root's side: none on a clean removal. Lingering (its user manager
    would start again at every boot), a process in its slice, a slot or lease worker, the frostline drop-ins of its slice and manager
    (`systemctl set-property` files; an administrator's own manager drop-ins are not ours and are not named), its store view's boot
    unit and its file, the namespace service's folders for it (its own, its slot and stand-in folders), any process of its uid (in the slice or not), and forward rules tagged
    with its uid (a table that cannot be read is named too)."""
    left: list[str] = []
    if os.path.lexists(os.path.join(LINGER_DIR, name)):
        left.append(f"lingering ({os.path.join(LINGER_DIR, name)})")
    slice_dir = os.path.join(CGROUP_USERS, f"user-{uid}.slice")
    for top, _dirs, files in os.walk(slice_dir):
        if "cgroup.procs" in files:
            with (
                contextlib.suppress(OSError),
                open(os.path.join(top, "cgroup.procs")) as f,
            ):
                if f.read().strip():
                    left.append(f"processes in {slice_dir}")
                    break
    if pids := _uid_processes(uid):
        shown = " ".join(map(str, pids[:10])) + (" ..." if len(pids) > 10 else "")
        left.append(
            f"{len(pids)} process{'es' if len(pids) != 1 else ''} of uid {uid} (pid {shown})"
        )
    if any(
        e.get("uid") == uid and _alive(e.get("pid"), e.get("start"))
        for e in _entries_read()  # the reader that removes nothing: no slot lock is held here
    ):
        left.append("a device slot or lease worker")
    for d in _member_dropin_dirs(uid):
        with contextlib.suppress(FileNotFoundError, NotADirectoryError):
            ours = sorted(
                f
                for f in os.listdir(d)
                if d.endswith(".slice.d") or f == os.path.basename(_manager_dropin(uid))
            )
            if ours:
                left.append(f"{d}: {', '.join(ours)}")
    unit = os.path.join(SYSTEM_UNITS, f"frostline-store@{uid}.service")
    if os.path.lexists(unit):
        left.append(f"the store view's boot unit file ({unit})")
    if os.path.lexists(N.account_dir(uid)):
        left.append(f"the namespace service's folder ({N.account_dir(uid)})")
    for what, folder in (
        ("slot", os.path.join(SLOTS_DIR, str(uid))),
        ("stand-in", os.path.join(N.STANDIN_DIR, str(uid))),
    ):
        if os.path.lexists(folder):
            left.append(f"the namespace service's {what} folder ({folder})")
    left += [
        f"the namespace service's file ({path})"
        for path in _member_run_files(uid)
        if os.path.lexists(path)
    ]
    with contextlib.suppress(FileNotFoundError, NotADirectoryError):
        for wants in sorted(os.listdir(SYSTEM_UNITS)):
            link = os.path.join(SYSTEM_UNITS, wants, f"frostline-store@{uid}.service")
            if wants.endswith(".wants") and os.path.lexists(link):
                left.append(f"the store view's boot unit ({link})")
    if N.forwards_guarded():
        import frostline_forward_lease as FL

        try:
            tags = [
                x for _c, _h, x in FL.Firewall().rules() if x.startswith(f"fwd:{uid}:")
            ]
        except (
            FL.Refused,
            OSError,
            ValueError,
        ) as e:  # a check that could not look says so, never "nothing left"
            left.append(f"forward rules could not be read: {e or type(e).__name__}")
        else:
            if tags:
                left.append(
                    f"{len(tags)} forward rule{'s' if len(tags) != 1 else ''} of uid {uid}"
                )
    return left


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
            not_for_one_owner()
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
            if "admin" in req:
                team["members"][name]["admin"] = req["admin"]
        try:
            save_team(team)
        except ValueError as e:
            raise refused(str(e), "bad-request") from e
    if slice_of is not None or type(box) is int:
        reapply_slices()
    out: dict[str, Any] = {"ok": True, "box_slots": team["box_slots"]}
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
        _write_fstab(new)
    return "already" if already else "hidden"


def _write_fstab(text: str) -> None:
    tmp = FSTAB + ".frostline.tmp"
    with open(tmp, "w") as f:
        f.write(text)
    os.chmod(tmp, 0o644)
    os.replace(tmp, FSTAB)


def fstab_shown(text: str, gid: int) -> str:
    """fstab_hiding undone: a /proc line that names the group loses hidepid= and gid=, and goes when only "defaults" is left on it. Every
    other line stays as it is, a /proc line that somebody wrote among them"""
    out = []
    for ln in text.splitlines(keepends=True):
        fields = ln.split()
        options = fields[3].split(",") if len(fields) > 3 else []
        ours = fields[1:3] == ["/proc", "proc"] and f"gid={gid}" in options
        if ours and not fields[0].startswith("#"):
            own = [o for o in options if not o.startswith(("hidepid=", "gid="))]
            if own in ([], ["defaults"]):
                continue
            ln = " ".join([*fields[:3], ",".join(own), *fields[4:]]) + "\n"
        out.append(ln)
    return "".join(out)


def show_processes() -> None:
    """hide_processes undone, as far as it is ours: only what names the group's gid. The mount first, then fstab, then the group."""
    try:
        gid = grp.getgrnam(PROC_GROUP).gr_gid
    except KeyError:
        return
    with open(MOUNTINFO) as f:
        hidden = proc_hidden(proc_options(f.read()), gid)
    if hidden:  # the live mount's own options (nosuid...), not the hidden fstab line that a plain remount would merge in
        options = ["--options-source=mtab", "-o", "remount,hidepid=off,gid=0"]
        done = root_run(["/usr/bin/mount", *options, "/proc"], 60)
        if done.returncode:
            raise refused(f"could not remount /proc: {_last(done)}", "proc")
    with open(FSTAB) as f:
        text = f.read()
    if (new := fstab_shown(text, gid)) != text:
        _write_fstab(new)
    done = root_run(["/usr/sbin/groupdel", PROC_GROUP], 60)
    if done.returncode:
        raise refused(f"the group {PROC_GROUP} stays: {_last(done)}", "proc")


# what install.sh writes for a team box (team_tmpfs) and apply_users_slice for all accounts together
TEAM_TMPFS_FILES = (
    "/etc/systemd/system/frostline-team-tmpfs.service",
    "/etc/sysctl.d/60-frostline-team.conf",
    "/etc/systemd/logind.conf.d/60-frostline-team.conf",
)
USERS_SLICE_FILES = ("50-MemoryMax.conf", "50-MemoryLow.conf")


def _team_left() -> bool:
    """whether something that only a team box gets is on this machine: a team-off that did not get through left it"""
    with contextlib.suppress(KeyError):
        return bool(grp.getgrnam(PROC_GROUP))
    return any(os.path.lexists(path) for path in TEAM_TMPFS_FILES)


def team_off() -> list[str]:
    """A team box with no member left is a one-person box again (docs/install.md, Uninstall): the registry goes, then what the team changed
    outside Frostline's own folders. Only files and values that Frostline wrote: a machine without a mark of a team is left as it is
    (a limit on user.slice there is the administrator's). -> what could not be taken back"""
    problems: list[str] = []
    with locked(TEAM_LOCK):
        team = load_team()
        if team and team["members"]:
            raise refused(
                f"on the team: {', '.join(sorted(team['members']))} (first, for each: sudo frostline team remove NAME)",
                "members",
            )
        if team is None and not _team_left():
            return problems
        with contextlib.suppress(FileNotFoundError):
            os.unlink(REGISTRY)

    def step(what: str, fn: Callable[[], object]) -> None:
        try:
            fn()
        except (N.Refused, OSError) as e:
            problems.append(f"{what}: {e}")

    def drop_files() -> None:
        unit = os.path.basename(TEAM_TMPFS_FILES[0])
        root_run(["/usr/bin/systemctl", "disable", "--now", unit], 60)
        users = os.path.join(SYSTEMD_CONTROL, "user.slice.d")
        for path in (
            *TEAM_TMPFS_FILES,
            *(os.path.join(users, name) for name in USERS_SLICE_FILES),
        ):
            with contextlib.suppress(FileNotFoundError):
                os.unlink(path)
        for folder in (os.path.dirname(TEAM_TMPFS_FILES[2]), users, SYSTEMD_CONTROL):
            with contextlib.suppress(OSError):
                os.rmdir(folder)  # only when empty
        root_run(["/usr/bin/systemctl", "daemon-reload"], 60)

    with locked(SLICES_LOCK):
        step("the accounts' limits", lambda: apply_users_slice(None))
        step("the files for shared memory and limits", drop_files)
    step("/proc", show_processes)
    return problems


def op_team_sync(
    conn: socket.socket | None, peer: PeerLike, req: dict[str, Any], fds: list[int]
) -> dict[str, Any]:
    """After a kit switch (root, the installer): every member's own units pick up the new kit. A unit that is not running is not
    started, except the cleanup timer, which members who joined before MEMBER_UNITS had it lack. A core of another kit waits for
    its devices only; one of this kit waits for its own jobs (internal_work), and keeps its units while a device is up. Who waits
    is "deferred": the service's tick restarts it then (team_sync_waiting). "silent" is a member whose manager did not answer: the
    tick tries it again, and the installer names it. Without a team: the ACCOUNTS the installer names, each with its own Frostline here."""
    team = load_team()
    out: dict[str, list[str]] = {
        k: [] for k in ("restarted", "skipped", "deferred", "silent")
    }
    named = req.get("accounts") or []
    if team is None and not (
        isinstance(named, list) and all(isinstance(n, str) for n in named)
    ):
        raise refused("accounts is a list of account names", "bad-request")
    with locked(TEAM_SYNC_LOCK):
        due = _sync_due()
        for name in sorted(team["members"] if team else set(named)):
            uid = _uid_here(name, team)
            if uid is None:
                out["skipped"].append(name)
                continue
            limit = (
                SILENT_S if len(out["silent"]) < 3 else 1.0
            )  # twenty that hang: half a minute
            result = sync_member(name, uid, time.time(), due.get(uid), limit)
            out[result].append(name)
    if team is None:
        return {"ok": True, **out}
    return {"ok": True, **out, "processes": hide_processes()}


def _uid_here(name: str, team: dict[str, Any] | None) -> int | None:
    """Whose core a sync may restart: a member's uid; without a team, the uid of an account that has a view of the shared store
    (STORE.a/UID.name, root's, names it), which each account's own install made."""
    if team is not None:
        return (team["members"].get(name) or {}).get("uid")
    root = N.store_root()
    try:
        uid = pwd.getpwnam(name).pw_uid
        with open(f"{root}.a/{uid}.name") as f:
            return uid if root and f.read(256).strip() == name else None
    except (KeyError, OSError):
        return None


def team_sync_waiting(now: float | None = None) -> list[str]:
    """The service's tick: each member whose sync waits (TEAM_SYNC_DUE) is synced again, so its core restarts once its own jobs end,
    or when it has waited TEAM_SYNC_WAIT_S. Nothing while a sync runs: that sync does it. Nor while a kit goes in: a core stopped
    under the installer's lock does not start again, and its socket fails (MEASURED 12-23: a second update found a member waiting from
    the first, who then had no core); and once the lock is gone, a list written for another kit is left to the
    installer's own sync, which comes after the self-test. Returns the members restarted."""
    with locked(TEAM_SYNC_LOCK, wait=False) as free:
        due = _sync_due() if free and not _kit_goes_in() else {}
        names = _names_of(due) if due else {}
        return [
            names[uid]
            for uid, since in sorted(due.items())
            if sync_member(
                names.get(uid, ""), uid, time.time() if now is None else now, since
            )
            == "restarted"
        ]


def _kit_goes_in() -> bool:
    try:
        with open(TEAM_SYNC_KIT) as f:
            ours = f.read() == N.KIT
    except OSError:
        ours = False  # none: a kit from before this file wrote the list
    # followed, as the units' own condition does: a link that leads nowhere is a killed installer's, and a core starts again
    return not ours or os.access(SWITCH_LOCK, os.F_OK)


def _names_of(uids: Iterable[int]) -> dict[int, str]:
    """{uid: name} of the members; without a team, of those of UIDS that are accounts"""
    team = load_team()
    if team is not None:
        return {e["uid"]: n for n, e in team["members"].items()}
    names = {}
    for uid in uids:
        with contextlib.suppress(KeyError):
            names[uid] = pwd.getpwuid(uid).pw_name
    return names


def _sync_due() -> dict[int, float]:
    """{uid: when its sync began to wait}. It fails toward the restart: a time that is not one (not finite, in the future) reads 0,
    the wait over; a record that cannot be read is said, removed, and every member reads 0."""
    try:
        with open(TEAM_SYNC_DUE) as f:
            raw = json.load(f)
        due = {int(k): float(v) for k, v in raw.items()}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, TypeError, AttributeError) as e:
        _say(
            f"the wait record cannot be read ({type(e).__name__}): every member's core restarts now"
        )
        with contextlib.suppress(OSError):
            os.unlink(TEAM_SYNC_DUE)
        return {
            m["uid"]: 0.0 for m in ((load_team() or {}).get("members") or {}).values()
        }
    for uid, since in due.items():
        if not math.isfinite(since) or since > time.time():
            _say(
                f"uid {uid}'s wait began at {since}, not a time: its core restarts now"
            )
            due[uid] = 0.0
    return due


def _say(what: str) -> None:
    print(f"frostline-nsd: team sync: {what}", file=sys.stderr, flush=True)


def sync_member(
    name: str, uid: int, now: float, since: float | None, limit: float = 1.0
) -> str:
    """One member's part of a team sync (held: TEAM_SYNC_LOCK): "restarted", "skipped", "deferred" or "silent". A deferred member is
    recorded with SINCE, when it began to wait (now, the first time), a silent one too, for TEAM_SYNC_WAIT_S at most (from the end of
    its devices, if an old core waited for them); any other answer ends its wait. LIMIT: how many seconds its manager has for each of the first questions."""
    result = _sync_member(name, uid, now, since, limit) if name else "skipped"
    due = _sync_due()
    if result == "deferred" or (
        result == "silent"
        and now - (now if since is None else since) < TEAM_SYNC_WAIT_S
    ):
        phones = result == "deferred" and _of_another_kit(uid)
        due[uid] = now if since is None or phones else since
    else:
        due.pop(uid, None)
    if due:  # root's alone, as the build lease is: who was building at an update is no member's to read
        with open(TEAM_SYNC_KIT, "w") as f:
            f.write(N.KIT)
        tmp = f"{TEAM_SYNC_DUE}.new"
        fd = os.open(
            tmp,
            os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC,
            0o600,
        )
        with open(fd, "w") as f:
            os.fchmod(
                fd, 0o600
            )  # a file left from before keeps its mode through O_CREAT
            json.dump({str(k): v for k, v in due.items()}, f)
        os.replace(tmp, TEAM_SYNC_DUE)
    else:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(TEAM_SYNC_DUE)
    return result


def _of_another_kit(uid: int) -> bool:
    """The account's core still runs in a namespace of the kit before. Until it restarts, this kit's `frostline` starts no phone on it
    (MEASURED 12-23: `unknown up argument "app_logs"`), and the shared cache it may be building is for that kit."""
    record = N.read_record(uid)
    return bool(record) and record.get("kit") != N.KIT


def _waits(name: str, uid: int, now: float, since: float | None) -> bool:
    """The account's own jobs (internal_work) end with its core: its restart waits while they run, TEAM_SYNC_WAIT_S at most from
    SINCE (when it began to wait; None: now)."""
    held, building = internal_work(uid)
    if not (held or building):
        return False
    if since is not None and now - since >= TEAM_SYNC_WAIT_S:
        _say(
            f"{name}'s wait is up ({now - since:.0f} s): its core restarts with its own jobs running"
        )
        return False
    if since is None:  # said once, when it begins: the tick asks again every 30 s
        _say(
            f"{name}'s core restarts when its own jobs end ({held} chore slot(s), build lease {'held' if building else 'none'};"
            f" at most {TEAM_SYNC_WAIT_S} s)"
        )
    return True


def _sync_member(
    name: str, uid: int, now: float, since: float | None, limit: float
) -> str:
    try:
        pw = pwd.getpwuid(uid)
    except KeyError:
        return "skipped"
    if pw.pw_name != name:
        return "skipped"
    old = _of_another_kit(uid)
    if since is not None and (counts(uid)[0] if old else _waits(name, uid, now, since)):
        return "deferred"  # the tick reads what the member waits for first: no root attach meanwhile
    # the member's view of the shared store: made again when the store was (the installer rebuilds it after a teardown, and a view of
    # an older store is not mounted); idempotent while it is there. Membership is read again and the view made under the lock
    # `team remove` holds while it takes the entry out: a remove that came after this sync began never has its view mounted again
    # after its teardown (it waits for this one attach, then detaches)
    with locked(TEAM_LOCK):
        team = load_team()
        if _uid_here(name, team) != uid:
            return "skipped"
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
        return "skipped"
    try:
        protect_manager(
            pw.pw_uid
        )  # root's, so a member whose devices are up gets it too (one who joined before it had none)
    except N.Refused:
        pass  # a systemctl that hangs is logged by root_run; the next sync tries again
    if not os.path.exists(f"/run/user/{pw.pw_uid}/bus"):
        return "skipped"  # no manager running: its units start with its next login (its view is made already)
    # Whatever is decided below. The manager still knows the unit of the kit before: a core that ends on its own, or that the person
    # restarts, would start from that kit, which the namespace service refuses, and after five tries no core is left. And a command
    # typed while the installer held its lock woke a core that may not start: systemd gives the socket up. The next `frostline` typed on
    # this machine starts it again, a laptop's call does not (all MEASURED 12-23, but the laptop)
    try:
        systemctl_user(pw, "daemon-reload", timeout=limit)
        core = ("frostline-core.service", "frostline-core.socket")
        failed = systemctl_user(pw, "is-failed", "--quiet", core[1], timeout=limit)
        if (
            failed.returncode == 0
        ):  # one the member stopped while it was well, or masked, stays
            _say(f"{name}'s core socket had failed: it listens again")
            systemctl_user(pw, "reset-failed", *core, timeout=limit)
            systemctl_user(pw, "start", core[1], timeout=limit)
    except N.Refused:
        _say(f"{name}'s systemd does not answer")
        return "silent"  # that member's, not the install's, to fix
    if counts(uid)[0]:
        if old:  # it started while the installer worked; left alone, this core would refuse every later `up`
            _say(f"{name}'s core runs another kit: it restarts when its devices end")
            return "deferred"
        if since is not None:
            _say(
                f"{name} (uid {uid}) started a device while its restart waited: it keeps its units until its next update"
            )
        return "skipped"
    if (
        since is None and not old and _waits(name, uid, now, since)
    ):  # the tick asked before the attach
        return "deferred"
    if since is not None:
        _say(f"{name}'s core restarts after {now - since:.0f} s")
    try:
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
        if team is not None:
            # the new kit's views and shared cache, built by the member's own account in the background. Without a team nothing makes
            # the builds take turns (the build lease is a team's), so an account's cache is built after its own next phone
            start_first_setup(pw)
    except N.Refused:
        return "skipped"  # a manager that does not answer is that member's, not the install's, to fix
    return "restarted"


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
        "boost.lease": op_cls(op_boost_lease, member),
    }
    return table


def gone(peer: PeerLike, conn: socket.socket, seconds: float) -> bool:
    """True when the caller has gone (its process ended, or it closed the connection: it gives a lease back that way)."""
    ready, _, _ = select.select([peer.pidfd, conn], [], [], seconds)
    if peer.pidfd in ready:
        return True
    if conn in ready:
        try:
            return conn.recv(64, socket.MSG_PEEK | socket.MSG_DONTWAIT) == b""
        except BlockingIOError:
            return False
        except OSError:
            return True
    return False


def boost_tokens() -> int:
    """the box's launch-boost tokens: one per 8 CPUs this service may use, at least one"""
    return max(1, int(frostline_cgroup.cpus_allowed()[0]) // 8)


def _lock_now(path: str) -> int | None:
    """the lock file at PATH held by this worker (an open descriptor), or None when another holds it"""
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd
    except BlockingIOError:
        os.close(fd)
        return None


def _lock_wait(path: str) -> int:
    """the lock file at PATH held by this worker, waited for (the fairness lock: held only for a few file reads)"""
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    return fd


def _stamp(name: str) -> None:
    """touch BOOST_DIR/NAME (a regular file, no link followed)"""
    path = os.path.join(BOOST_DIR, name)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        os.utime(fd)
    finally:
        os.close(fd)


def _stamped(name: str) -> float | None:
    """the time BOOST_DIR/NAME was last touched, or None (none, or not a regular file)"""
    try:
        st = os.lstat(os.path.join(BOOST_DIR, name))
    except OSError:
        return None
    return st.st_mtime if stat.S_ISREG(st.st_mode) else None


def _boost_name(uid: int) -> str:
    return pwd.getpwuid(uid).pw_name if _known(uid) else f"uid {uid}"


def _waiting_since(uid: int, now: float) -> float | None:
    """when the account was first refused a token, while that wait still counts (BOOST_FAIR_S), else None"""
    when = _stamped(f"wait-{uid}")
    return when if when is not None and now - when < BOOST_FAIR_S else None


def _first_refusal(uid: int, now: float) -> None:
    """stamp the account as waiting from now, unless it already waits: a refusal never moves an account's place"""
    if _waiting_since(uid, now) is None:
        _stamp(f"wait-{uid}")


def _others_waiting(uid: int, now: float, before: float | None) -> bool:
    """True when another account was refused a token before BEFORE (any time, when None), within BOOST_FAIR_S, and has not been
    served since"""
    for name in os.listdir(BOOST_DIR):
        if not name.startswith("wait-") or name == f"wait-{uid}":
            continue
        when = _stamped(name)
        if (
            when is not None
            and now - when < BOOST_FAIR_S
            and (before is None or when < before)
        ):
            return True
    return False


_boost_switch_warned = False  # a writable switch file is said once per worker


def boost_switched_off() -> bool:
    """True when the admin's switch file holds 0, off, false or no (any case). Opened without following a link or blocking; it counts only as a regular file of
    root's of at most 16 bytes, so anything else is no switch and the boost stays on (the same rules as the core's reader). A
    switch file its group or others may write is off, said once."""
    try:
        fd = os.open(
            BOOST_SWITCH, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
        )
    except OSError:
        return False
    try:
        st = os.fstat(fd)
        if (
            not stat.S_ISREG(st.st_mode)
            or st.st_uid != BOOST_SWITCH_OWNER
            or st.st_size > 16
        ):
            return False
        if (
            st.st_mode & 0o022
        ):  # SEC-REV-2500 (d): another account could have flipped it; an admin's mistake, so off
            global _boost_switch_warned
            if not _boost_switch_warned:
                _boost_switch_warned = True
                print(
                    f"frostline-nsd: {BOOST_SWITCH} is group- or other-writable: launch boosts are off",
                    file=sys.stderr,
                    flush=True,
                )
            return True
        word = os.read(fd, 16).decode("ascii", "replace").strip().lower()
        return word in (
            "0",
            "off",
            "false",
            "no",
        )  # REV-2500 N5: the core reads the same words
    except OSError:
        return False
    finally:
        os.close(fd)


def op_boost_lease(
    conn: socket.socket, peer: PeerLike, req: dict[str, Any], fds: list[int]
) -> None:
    """boost.lease {device}: one of the box's launch-boost tokens, which the caller's core uses to give a `--cpus share` device's
    boot a higher CPU weight and the host's reserve CPUs (DESIGN-share-launch-boost.md). At most boost_tokens() leases at a time
    on the box and one per account: devices that start together, or one member's, never put every boot onto the reserve CPUs.
    The lease is the connection: it ends when the caller closes it, when the caller's process ends, or after BOOST_TTL_S. No
    token is an answer, not a refusal: {"granted": false, "why": ...}; the device then boots as it would without the boost."""
    require_member(
        peer
    )  # a team box refuses a stranger; a personal box has one account
    device = req.get("device")
    if not isinstance(device, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", device):
        raise refused("boost.lease needs the device's name", "usage")
    if (
        boost_switched_off()
    ):  # the admin's switch is the box's, whatever an account's core was told
        proto.send_frame(conn, {"ok": True, "granted": False, "why": "switch off"})
        return
    os.makedirs(BOOST_DIR, mode=0o700, exist_ok=True)
    mine = _lock_now(os.path.join(BOOST_DIR, f"uid-{peer.uid}"))
    if mine is None:
        proto.send_frame(
            conn,
            {
                "ok": True,
                "granted": False,
                "why": "another of your devices holds a launch boost",
            },
        )
        return
    token, why, since = None, "", 0.0
    try:
        # FIFO across accounts: an account's first refusal stamps it as waiting, and later
        # refusals keep that time. An account that held a token within BOOST_FAIR_S gives way only to an account refused before it
        # was (to any waiting account when it waits for none), and waits itself. Being served clears the stamp. Two accounts that
        # both just held never refuse each other: the one refused first is served.
        fair = _lock_wait(os.path.join(BOOST_DIR, "fair.lock"))
        try:
            now = time.time()
            held = _stamped(f"held-{peer.uid}")
            if (
                held is not None
                and now - held < BOOST_FAIR_S
                and _others_waiting(peer.uid, now, _waiting_since(peer.uid, now))
            ):
                why = "another account is waiting for a launch boost"
            else:
                for k in range(boost_tokens()):
                    token = _lock_now(os.path.join(BOOST_DIR, f"token-{k}"))
                    if token is not None:
                        break
                why = (
                    ""
                    if token is not None
                    else "every launch boost of this box is taken"
                )
            if token is None:
                _first_refusal(peer.uid, now)
            else:
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(os.path.join(BOOST_DIR, f"wait-{peer.uid}"))
        finally:
            os.close(fair)
        if token is None:
            proto.send_frame(conn, {"ok": True, "granted": False, "why": why})
            return
        since = time.monotonic()
        print(
            f"frostline-nsd: launch boost to {_boost_name(peer.uid)} for {device}",
            file=sys.stderr,
            flush=True,
        )
        proto.send_frame(conn, {"ok": True, "granted": True, "ttl_s": BOOST_TTL_S})
        end = since + BOOST_TTL_S
        while (left := end - time.monotonic()) > 0 and not gone(
            peer, conn, min(BOOST_TICK_S, left)
        ):
            pass
    finally:
        if token is not None:
            _stamp(f"held-{peer.uid}")
            os.close(token)
            print(
                f"frostline-nsd: launch boost of {_boost_name(peer.uid)} for {device} ended after {time.monotonic() - since:.1f} s",
                file=sys.stderr,
                flush=True,
            )
        os.close(mine)


def select_ready(fd: int, seconds: float = 0) -> bool:
    return bool(select.select([fd], [], [], seconds)[0])


def main(argv: list[str]) -> int:
    print("frostline_arbiter.py is a module of frostline_nsd.py", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
