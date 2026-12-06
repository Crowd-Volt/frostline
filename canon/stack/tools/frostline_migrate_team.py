#!/usr/bin/python3 -IB
"""frostline_migrate_team.py: move a 4.38 team box (one `frostline` service user, one shared state, members' data told apart by owner
records and by the names `@member` / `@member@device` / `u<uid>-NAME`) to the per-account layout of tenancy P3 (every member has its own
core and its own state). One step, no way back; docs/TEAM-MIGRATION.md is the procedure around it.

  plan   --state OLD --svc NAME [--admin NAME]...   what would move for each member, as JSON; changes nothing. Exit 1 when it
                                                      refuses (a collision, a missing account, too little space, a device still up)
  apply  --plan FILE                                 copies each member's data into the member's own state, as the member

The rules (every one is a line of the plan, so the administrator reads them before anything moves):

  * Members are the members of the group `frostline-users` (the 4.38 team). The administrators are the members of `frostline-admin`
    (or --admin names): they get `admin: true` in the registry, and the data that belonged to no member.
  * apps/NAME.app (a shared app) goes to EVERY member: a copy each, the members' disks pay for it (the plan says how much).
    apps/MEMBER/NAME.app (a member's own build) goes to that member, and wins over a shared app of the same name, as it did.
  * appdata/@MEMBER (the member's default device) becomes appdata/default, appdata/@MEMBER@u<uid>-NAME becomes appdata/NAME and
    appdata/@MEMBER@NAME stays appdata/NAME: a member's names are their own now. Two sources for one name are a collision: the plan
    refuses until the administrator moves one aside. appdata-snapshots/@MEMBER/* becomes appdata-snapshots/local/*.
  * runs/ID goes to the member the owner record names; a run with no owner and the folders logs/ and snapshots/ go to the first
    administrator (the data nobody owned is the administrators', named in the plan).
  * control-socket/client-manifest.key and .seq (the key that signs the client manifests every laptop pinned) go to every member:
    the invites already handed out stay valid.
  * What belongs to an account that is not a member (data left by a removed member) is NOT moved and is listed: adopt it by hand.
  * Never moved: the runtime (cache, derived, protected views), device folders, controller-runs, the old core.json: the installer's
    store and each member's first launches make them again.

The old tree is only READ, by the service user itself (`runuser -u SVC`: tar stores links as links and never follows them), and
every new file is written by the member it is for, so nothing in the old tree (an app ran as that user) and nothing a member planted
can steer a root write; root never chowns or chmods anything inside a member's folders. The old state stays where it is.
"""

import json
import os
import pwd
import re
import sqlite3
import subprocess
import sys
from collections.abc import Callable
from typing import Any

DEVICE_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z-]{0,63}$")
RUN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
NAME_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
APP_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ -]{0,127}\.app$")
BACKGROUND = ("bgcache", "bgls")
MANIFEST = ("client-manifest.key", "client-manifest.seq")
USERS_GROUP = "frostline-users"
ADMIN_GROUP = "frostline-admin"
FLOOR_FREE_GB = 10  # kept free on each member's disk after the copy

COLLECT_PY = r"""
import json, os, sqlite3, sys
state = sys.argv[1]
out = {"apps": [], "private": {}, "appdata": [], "snapshots": {}, "runs": [], "owners": {"device": {}, "run": {}}, "manifest": [], "sizes": {}, "folders": []}
def ls(p):
    try:
        return sorted(os.listdir(os.path.join(state, p)))
    except OSError:
        return []
def isdir(p):
    return os.path.isdir(os.path.join(state, p)) and not os.path.islink(os.path.join(state, p))
for n in ls("apps"):
    if n.startswith("."): continue
    if n.endswith(".app") and isdir("apps/" + n): out["apps"].append(n)
    elif isdir("apps/" + n): out["private"][n] = [a for a in ls("apps/" + n) if a.endswith(".app") and isdir("apps/%s/%s" % (n, a))]
out["appdata"] = [n for n in ls("appdata") if isdir("appdata/" + n) and not n.startswith(".")]
for n in ls("appdata-snapshots"):
    if isdir("appdata-snapshots/" + n) and not n.startswith("."):
        out["snapshots"][n] = [e for e in ls("appdata-snapshots/" + n) if isdir("appdata-snapshots/%s/%s" % (n, e)) and not e.startswith(".")]
out["runs"] = [n for n in ls("runs") if isdir("runs/" + n)]
out["manifest"] = [n for n in ls("control-socket") if n in ("client-manifest.key", "client-manifest.seq")]
out["folders"] = [n for n in ("logs", "snapshots") if isdir(n)]
path = os.path.join(state, "control-socket/tap-state.sqlite")
if os.path.exists(path):
    db = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
    if db.execute("SELECT 1 FROM sqlite_master WHERE name = 'owners'").fetchone():
        for kind, name, owner in db.execute("SELECT kind, name, owner FROM owners LIMIT 200000"):
            if kind in out["owners"]: out["owners"][kind][name] = owner
def du(p):
    total = 0
    for root, dirs, files in os.walk(os.path.join(state, p), followlinks=False):
        for f in files:
            try: total += os.lstat(os.path.join(root, f)).st_size
            except OSError: pass
    return total
for n in out["apps"]: out["sizes"]["apps/" + n] = du("apps/" + n)
for m, names in out["private"].items():
    for a in names: out["sizes"]["apps/%s/%s" % (m, a)] = du("apps/%s/%s" % (m, a))
for n in out["appdata"]: out["sizes"]["appdata/" + n] = du("appdata/" + n)
for n in out["runs"]: out["sizes"]["runs/" + n] = du("runs/" + n)
for n in out["folders"]: out["sizes"][n] = du(n)
for m, names in out["snapshots"].items():
    for e in names: out["sizes"]["appdata-snapshots/%s/%s" % (m, e)] = du("appdata-snapshots/%s/%s" % (m, e))
print(json.dumps(out))
"""


class Refused(Exception):
    pass


def device_name(raw: str, uid: int) -> str:
    """The new name of a member's device: `u<uid>-lap1` is `lap1`; a name the member gave themselves stays."""
    prefix = f"u{uid}-"
    return (
        raw[len(prefix) :] if raw.startswith(prefix) and len(raw) > len(prefix) else raw
    )


def plan(
    members: list[dict[str, Any]],
    admins: list[str],
    listing: dict[str, Any],
    free_gb: Callable[[str], float] | None = None,
    ports: dict[str, int] | None = None,
    disk: Callable[[str], str] | None = None,
    where: dict[str, str] | None = None,
    skipped: list[str] | None = None,
    mem_total: int | None = None,
) -> dict[str, Any]:
    """The whole move as data. `members`: [{name, uid, home}] in order; `listing`: what COLLECT_PY printed. No file is touched."""
    names = [m["name"] for m in members]
    out: dict[str, Any] = {
        "v": 1,
        "ok": True,
        "admins": [a for a in admins if a in names],
        "members": {},
        "leftover": [],
        "problems": [],
        "notes": [],
        "where": where
        or {},  # the old state and the service user it was read as: a resumed install needs them after the markers are gone
    }
    if not out["admins"]:
        out["problems"].append(
            "no administrator: name one with --admin (a member of the group frostline-admin, or --admin NAME)"
        )
    first_admin = out["admins"][0] if out["admins"] else None
    uid_of = {m["name"]: m["uid"] for m in members}
    sizes = listing.get("sizes", {})
    per: dict[str, dict[str, Any]] = {
        n: {"copy": [], "bytes": 0, "manifest": bool(listing.get("manifest"))}
        for n in names
    }

    def add(member: str, kind: str, src: str, dst: str, size: int = 0) -> None:
        # (kind, src, dst): src is under the old state, dst under the member's own state. Two sources for one name keep both: the second
        # lands as NAME-alt (named in the notes), so nobody can hold the move up by planting a name
        taken = {c["dst"] for c in per[member]["copy"]}
        if dst in taken:
            n = 1
            while f"{dst}-alt{n}" in taken:
                n += 1
            out["notes"].append(
                f"{member}: {src} and an earlier source both become {dst}; this one is kept as {dst}-alt{n}"
            )
            dst = f"{dst}-alt{n}"
        per[member]["copy"].append({"kind": kind, "src": src, "dst": dst})
        per[member]["bytes"] += size

    private = listing.get("private", {})
    for member in names:
        own = {a for a in private.get(member, [])}
        for app in listing.get("apps", []):
            if app not in own:
                add(
                    member,
                    "app",
                    f"apps/{app}",
                    f"apps/{app}",
                    sizes.get(f"apps/{app}", 0),
                )
        for app in sorted(own):
            add(
                member,
                "app",
                f"apps/{member}/{app}",
                f"apps/{app}",
                sizes.get(f"apps/{member}/{app}", 0),
            )
    for who in private:
        if who not in names:
            out["leftover"].append(
                f"apps/{who}: private apps of {who}, who is not a member"
            )
    unowned: list[str] = []
    for raw in listing.get("appdata", []):
        src = f"appdata/{raw}"
        size = sizes.get(src, 0)
        if raw.startswith("@"):
            owner, _, dev = raw[1:].partition("@")
            if owner not in uid_of:
                out["leftover"].append(f"{src}: data of {owner}, who is not a member")
                continue
            dst = "default" if not dev else device_name(dev, uid_of[owner])
            if dev and not DEVICE_RE.match(dst):
                out["problems"].append(f"{src}: {dst!r} is not a device name")
                continue
            add(owner, "appdata", src, f"appdata/{dst}", int(size))
        elif raw in BACKGROUND:
            continue
        else:
            unowned.append(raw)
    for raw in unowned:  # what no member's name is on: the first administrator's; never over a member's own data of that name
        src = f"appdata/{raw}"
        if not first_admin:
            continue
        dst = f"appdata/{raw}"
        if any(c["dst"] == dst for c in per[first_admin]["copy"]):
            dst = f"appdata/{raw}-pre-team"
            out["notes"].append(
                f"{src}: {first_admin} already has data of that name from the team, so it is kept as {dst}"
            )
        else:
            out["notes"].append(
                f"{src}: no owner in its name, so it goes to {first_admin} (an administrator)"
            )
        add(first_admin, "appdata", src, dst, sizes.get(src, 0))
    for who, entries in listing.get("snapshots", {}).items():
        member = who[1:] if who.startswith("@") else ""
        if member not in uid_of:
            out["leftover"].append(
                f"appdata-snapshots/{who}: snapshots of {who}, who is not a member"
            )
            continue
        for e in entries:
            add(
                member,
                "snapshot",
                f"appdata-snapshots/{who}/{e}",
                f"appdata-snapshots/local/{e}",
                sizes.get(f"appdata-snapshots/{who}/{e}", 0),
            )
    owners = listing.get("owners", {}).get("run", {})
    for run in listing.get("runs", []):
        if not RUN_RE.match(run):
            continue
        owner = owners.get(run)
        target = owner if owner in uid_of else first_admin
        if owner and owner not in uid_of:
            out["leftover"].append(f"runs/{run}: run of {owner}, who is not a member")
            continue
        if target:
            add(
                target, "run", f"runs/{run}", f"runs/{run}", sizes.get(f"runs/{run}", 0)
            )
    if first_admin:
        for folder in listing.get("folders", []):
            add(first_admin, "folder", folder, folder, sizes.get(folder, 0))
    for m in members:
        row = per[m["name"]]
        row["uid"], row["admin"] = m["uid"], m["name"] in out["admins"]
        row["port"] = (ports or {}).get(m["name"])  # the port their laptops dial: kept
        row["gb"] = round(row["bytes"] / 2**30, 2)
    # who becomes a member and who does not: printed by the installer before anything moves
    out["accounts"] = member_notes(names, per, out["admins"], mem_total) + list(
        skipped or []
    )
    if (
        free_gb is not None
    ):  # per filesystem: members whose homes share a disk share its room
        by_disk: dict[str, list[dict[str, Any]]] = {}
        for m in members:
            by_disk.setdefault((disk or disk_of)(m["home"]), []).append(m)
        for dev, group in by_disk.items():
            need = sum(per[m["name"]]["gb"] for m in group)
            free = free_gb(group[0]["home"])
            if free - need < FLOOR_FREE_GB:
                names = ", ".join(m["name"] for m in group)
                out["problems"].append(
                    f"{names}: {need:.1f} GB to copy into {dev}, {free:.0f} GB free (at least {FLOOR_FREE_GB} GB must stay free)"
                )
    out["members"] = per
    out["ok"] = not out["problems"]
    return out


# ---- reading the box --------------------------------------------------------------------------------------------------------------


def group_members(name: str) -> list[str]:
    import grp

    try:
        g = grp.getgrnam(name)
    except KeyError:
        return []
    primary = [
        p.pw_name for p in pwd.getpwall() if p.pw_gid == g.gr_gid
    ]  # an account whose primary group it is has no gr_mem entry
    return sorted(set(g.gr_mem) | set(primary))


def member_notes(
    names: list[str],
    per: dict[str, dict[str, Any]],
    admins: list[str],
    mem_total: int | None,
) -> list[str]:
    """Who becomes a member and what that costs each: every member takes an equal part of this box's memory, whether it runs devices
    or not, so an unused account shrinks everybody's."""
    if not names:
        return []
    share = ""
    if (
        mem_total
    ):  # the arbiter's slice_limits with the same slots for every member: MemoryHigh
        high = int(0.9 * mem_total / len(names)) * 9 // 10
        share = f", about {high / 2**30:.1f} of {mem_total / 2**30:.1f} GiB each"
    out = [
        f"{len(names)} account{'s' if len(names) != 1 else ''} become members of the team: {', '.join(names)}."
        f" The box's memory is divided between ALL members{share}."
    ]
    for n in names:
        own = [
            c
            for c in per[n]["copy"]
            if c["kind"] != "app" or c["src"].startswith(f"apps/{n}/")
        ]
        if not own and n not in admins:
            out.append(
                f"{n}: owns nothing in the old state. If it runs no devices, take it off the team after the move, so that the"
                f" others get its memory: sudo frostline team remove {n}"
            )
    return out


def accounts(names: list[str]) -> tuple[list[dict[str, Any]], list[str]]:
    """The accounts of the old group that become members, and a line for each system account, which does not (the arbiter takes
    only people). A person the arbiter would refuse (no home folder, a name it cannot hold) stops the move: their data."""
    out: list[dict[str, Any]] = []
    skipped: list[str] = []
    for n in names:
        try:
            pw = pwd.getpwnam(n)
        except KeyError as e:
            raise Refused(
                f"{n} is in the group {USERS_GROUP} but has no account"
            ) from e
        if not 1000 <= pw.pw_uid < 60000:
            skipped.append(
                f"{n} (uid {pw.pw_uid}) is NOT made a member: it is a system account, and only people join a team"
            )
            continue
        if not os.path.isabs(pw.pw_dir) or not os.path.isdir(pw.pw_dir):
            raise Refused(
                f"{n} has no home folder ({pw.pw_dir}): create or mount it, or take the account out of the group {USERS_GROUP}"
            )
        if not NAME_RE.match(n):
            raise Refused(
                f"{n} cannot be a member of the new team: an account name is lowercase letters, digits, - and _"
            )
        out.append({"name": n, "uid": pw.pw_uid, "gid": pw.pw_gid, "home": pw.pw_dir})
    return out, skipped


def read_ports(path: str = "/etc/frostline/serve-ports") -> dict[str, int]:
    """The 4.38 team's member -> serve port map (root's file); a missing file is no ports (the members get fresh ones)."""
    try:
        with open(path) as f:
            doc = json.load(f)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        raise Refused(f"{path}: {e}") from e
    if not isinstance(doc, dict) or not all(
        isinstance(k, str) and type(v) is int for k, v in doc.items()
    ):
        raise Refused(f"{path} is not a map of account names to ports")
    return doc


def collect(state: str, svc: str) -> dict[str, Any]:
    """The old state's listing, read by the service user itself (read-only; root never walks the tree)."""
    done = subprocess.run(
        [
            "/usr/sbin/runuser",
            "-u",
            svc,
            "--",
            "/usr/bin/python3",
            "-I",
            "-c",
            COLLECT_PY,
            state,
        ],
        capture_output=True,
        text=True,
        timeout=600,
        cwd="/",
        env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C"},
    )
    if done.returncode:
        raise Refused(
            f"reading {state} as {svc} failed: {(done.stderr or done.stdout).strip()[-300:]}"
        )
    return json.loads(done.stdout)


def disk_of(home: str) -> str:
    """The filesystem a home folder is on (its device number): homes on one disk share its free space."""
    probe = home
    while not os.path.exists(probe):
        probe = os.path.dirname(probe)
    return str(os.stat(probe).st_dev)


def free_gb(home: str) -> float:
    probe = home
    while not os.path.exists(probe):
        probe = os.path.dirname(probe)
    s = os.statvfs(probe)
    return s.f_bavail * s.f_frsize / 2**30


# ---- applying it ------------------------------------------------------------------------------------------------------------------

Runner = Callable[[list[str], list[str]], object]


def copy_one(
    state: str,
    svc: str,
    member: dict[str, Any],
    dest_state: str,
    item: dict[str, str],
    run: Runner | None = None,
) -> None:
    """One item, as the old service user reads it and the member writes it: a tar between the two, into a `.moving` folder the member
    owns, renamed into place by the member. Never over what the member already has."""
    src, dst = item["src"], item["dst"]
    parent, base = os.path.split(src)
    target = os.path.join(dest_state, dst)
    moving = target + ".moving"
    as_member = ["/usr/sbin/runuser", "-u", member["name"], "--"]
    reader = [
        "/usr/sbin/runuser",
        "-u",
        svc,
        "--",
        "/usr/bin/tar",
        "--sparse",
        "-C",
        os.path.join(state, parent),
        "-cf",
        "-",
        "--",
        base,
    ]
    writer_mk = as_member + [
        "/usr/bin/sh",
        "-c",
        'if [ -e "$1" ] || [ -L "$1" ]; then exit 3; fi; rm -rf -- "$1.moving" && mkdir -p -m 0700 -- "$(dirname -- "$1")" && mkdir -m 0700 -- "$1.moving"',
        "sh",
        target,
    ]
    writer = as_member + [
        "/usr/bin/tar",
        "--strip-components=1",
        "--no-same-owner",
        "--no-same-permissions",
        "-C",
        moving,
        "-xf",
        "-",
    ]
    finish = as_member + [
        "/usr/bin/sh",
        "-c",
        'chmod 0700 -- "$1.moving" && mv -T -- "$1.moving" "$1"',
        "sh",
        target,
    ]
    if run is not None:  # the unit tests' runner records the commands
        run(reader, writer)
        return
    env = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C"}
    done = subprocess.run(writer_mk, capture_output=True, text=True, env=env, cwd="/")
    if done.returncode == 3:  # the member already has it: nothing is replaced
        return
    if done.returncode:
        raise Refused(
            f"{dst} for {member['name']}: {(done.stderr or '').strip()[-200:]}"
        )
    with subprocess.Popen(reader, stdout=subprocess.PIPE, env=env, cwd="/") as r:
        w = subprocess.run(
            writer, stdin=r.stdout, capture_output=True, text=True, env=env, cwd="/"
        )
        assert r.stdout is not None
        r.stdout.close()
        if r.wait() or w.returncode:
            raise Refused(
                f"copying {src} to {member['name']} failed: {(w.stderr or '').strip()[-200:]}"
            )
    done = subprocess.run(finish, capture_output=True, text=True, env=env, cwd="/")
    if done.returncode:
        raise Refused(
            f"{dst} for {member['name']}: {(done.stderr or '').strip()[-200:]}"
        )


def apply_manifest(
    state: str, svc: str, member: dict[str, Any], dest_state: str
) -> None:
    """The key that signs the client manifests, as the member's own copy: one key for the team, as before."""
    env = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C"}
    for f in MANIFEST:
        src = os.path.join(state, "control-socket", f)
        read = subprocess.run(
            ["/usr/sbin/runuser", "-u", svc, "--", "/usr/bin/cat", "--", src],
            capture_output=True,
            env=env,
            cwd="/",
        )
        if read.returncode:
            continue
        target = os.path.join(dest_state, "control-socket", f)
        write = subprocess.run(
            [
                "/usr/sbin/runuser",
                "-u",
                member["name"],
                "--",
                "/usr/bin/sh",
                "-c",
                'umask 077; mkdir -p -m 0700 -- "$(dirname -- "$1")" && test ! -e "$1" && cat > "$1.new" && mv -- "$1.new" "$1"',
                "sh",
                target,
            ],
            input=read.stdout,
            capture_output=True,
            env=env,
            cwd="/",
        )
        if write.returncode not in (0, 1):
            raise Refused(
                f"{f} for {member['name']}: {write.stderr.decode(errors='replace')[-200:]}"
            )


def ensure_state(member: dict[str, Any], dest_state: str) -> None:
    """The member's own state folder, 0700, made by the member (the service refuses a state folder anyone else can enter)."""
    done = subprocess.run(
        [
            "/usr/sbin/runuser",
            "-u",
            member["name"],
            "--",
            "/usr/bin/sh",
            "-c",
            'mkdir -p -- "$(dirname -- "$1")" && mkdir -p -m 0700 -- "$1" && chmod 0700 -- "$1"',
            "sh",
            dest_state,
        ],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C"},
        cwd="/",
    )
    if done.returncode:
        raise Refused(
            f"{dest_state} for {member['name']}: {(done.stderr or '').strip()[-200:]}"
        )


def apply(
    doc: dict[str, Any],
    state: str,
    svc: str,
    members: list[dict[str, Any]],
    only: str | None = None,
) -> dict[str, Any]:
    """Every member's copy, one member at a time; a member whose copy fails does not stop the others (it is named in `failed`, and the
    same command again finishes it: an item a member already has is skipped). Members the plan does not know (added to the group after
    the plan was made) are named in `unplanned` and left to `team add`."""
    if not doc.get("ok"):
        raise Refused("the plan has problems: " + "; ".join(doc.get("problems", [])))
    done: dict[str, int] = {}
    failed: dict[str, str] = {}
    unplanned = [m["name"] for m in members if m["name"] not in doc["members"]]
    for m in members:
        if (only and m["name"] != only) or m["name"] not in doc["members"]:
            continue
        row = doc["members"][m["name"]]
        dest = os.path.join(m["home"], ".local", "state", "frostline")
        try:
            ensure_state(m, dest)
            n = 0
            for item in row["copy"]:
                copy_one(state, svc, m, dest, item)
                n += 1
            if row["manifest"]:
                apply_manifest(state, svc, m, dest)
            done[m["name"]] = n
        except (Refused, OSError, subprocess.SubprocessError) as e:
            failed[m["name"]] = str(e)[:300]
    return {"ok": not failed, "copied": done, "failed": failed, "unplanned": unplanned}


def register(
    doc: dict[str, Any],
    first: str,
    box_slots: int,
    ask: Callable[..., dict[str, Any]] | None = None,
    live: set[str] | None = None,
) -> dict[str, Any]:
    """The new team's registry through the arbiter (root's operations): `first` (the account that runs the installer, an administrator,
    already given its store view and units) makes the box a team box; every other member is added with the port their laptops already
    dial and their old administrator flag."""
    if ask is None:
        sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
        import frostline_nsproto as proto

        def ask(op: str, **fields: object) -> dict[str, Any]:  # type: ignore[misc]
            reply = proto.call(op, fields, path=proto.ROOT_SOCKET, timeout=1800)
            if not reply.get("ok"):
                raise Refused(f"{op}: {reply.get('err', 'refused')}")
            return reply

    rows = {
        n: r for n, r in doc["members"].items() if live is None or n in live
    }  # a member taken out of the group since is not registered
    if first not in rows or not rows[first]["admin"]:
        raise Refused(f"{first} is not an administrator of the old team")
    taken = {r["port"] for r in rows.values() if r.get("port")}
    port = rows[first].get("port")
    if not port:  # no old port: the lowest one no other member's laptops dial
        port = next(p for p in range(7401, 7500) if p not in taken)
    ask("team.set", box_slots=box_slots, init=first, port=port)
    added = [first]
    # members whose laptops already dial a port first (it is theirs), then the others: the arbiter gives those the lowest free one
    for name in sorted(
        (n for n in rows if n != first), key=lambda n: (not rows[n].get("port"), n)
    ):
        fields: dict[str, Any] = {"name": name, "admin": rows[name]["admin"]}
        if rows[name].get("port"):
            fields["port"] = rows[name]["port"]
        ask("team.add", **fields)
        added.append(name)
    return {"ok": True, "members": added}


def main(argv: list[str]) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="frostline_migrate_team.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan")
    p.add_argument("--state", required=True)
    p.add_argument("--svc", required=True)
    p.add_argument("--admin", action="append", default=[])
    p.add_argument("--out")
    a = sub.add_parser("apply")
    a.add_argument("--plan", required=True)
    a.add_argument("--state", required=True)
    a.add_argument("--svc", required=True)
    a.add_argument("--only")
    r = sub.add_parser("register")
    r.add_argument("--plan", required=True)
    r.add_argument("--first", required=True)
    r.add_argument("--box-slots", type=int, default=24)
    args = ap.parse_args(argv)
    if os.geteuid() != 0:
        print("frostline_migrate_team.py: run as root", file=sys.stderr)
        return 2
    try:
        members, skipped = accounts(group_members(USERS_GROUP))
        if args.cmd == "plan":
            admins = list(
                dict.fromkeys(args.admin + group_members(ADMIN_GROUP))
            )  # --admin names come first: the first one gets what nobody owned
            doc = plan(
                members,
                admins,
                collect(args.state, args.svc),
                free_gb,
                read_ports(),
                where={"state": args.state, "svc": args.svc},
                skipped=skipped,
                mem_total=os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE"),
            )
            text = json.dumps(doc, indent=1, sort_keys=True)
            if args.out:
                with open(args.out, "w") as f:
                    f.write(text + "\n")
            print(text)
            return 0 if doc["ok"] else 1
        with open(args.plan) as f:
            doc = json.load(f)
        if args.cmd == "register":
            print(
                json.dumps(
                    register(
                        doc,
                        args.first,
                        args.box_slots,
                        live={m["name"] for m in members},
                    )
                )
            )
            return 0
        result = apply(doc, args.state, args.svc, members, args.only)
        print(json.dumps(result))
        if result["failed"]:
            for who, why in sorted(result["failed"].items()):
                print(f"frostline_migrate_team.py: {who}: {why}", file=sys.stderr)
        return 0 if result["ok"] else 1
    except Refused as e:
        print(f"frostline_migrate_team.py: {e}", file=sys.stderr)
        return 1
    except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError) as e:
        print(f"frostline_migrate_team.py: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
