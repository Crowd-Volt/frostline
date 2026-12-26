"""frostline_fwlease.py: the forward lease, an operation of the namespace service (tenancy P3; ARBITER.md). It is what the forward
supervisor (`frostline_mount.py forward-run`, started through sudo by the member) used to be, now that no member has sudo.

A device dials ADDR:PORT; the bytes should leave from the member's laptop. The service, as root and from the kernel's word about its
peer, does the part that needs root and is a boundary between members:

  * the address is computed here from the peer's uid and the device's name, never taken from the message, so a member cannot ask
    for another member's address;
  * the listener is bound here on ADDR:HIGH, an explicit port the kernel keeps bound for the socket's life (so its holder cannot move
    it), with SO_MARK, which only root can set;
  * two nft rules per forward, tagged with the member's uid, the worker's pid and start time: the DNAT ADDR:PORT -> ADDR:HIGH and the
    admission of new connections to exactly ADDR:HIGH (frostline_forward_lease.Firewall); added together only when the agent asks
    for it, after its own checks, and deleted together before the listener is closed. The box guard refuses every other new
    connection to a device address, so no socket a member holds or moves (an accepted connection can be rebound) receives a device's
    connection anywhere but on its own live lease;
  * the localhost redirect (--localhost) is attached for the device's own app unit only: a unit the service started for this member
    (the slot table names it), whose cgroup folder belongs to the member.

The lease lasts as long as the agent's process: the connection's SO_PEERPIDFD says when it is gone. The connection itself carries the
control channel the old supervisor had: after the framed reply (which carries the listener), the agent sends the byte `R` (activate;
answered by one JSON line, `{}` or {"kind","message"}), then, for --localhost, a device unit name and a newline (one JSON line back).
"""

import errno
import json
import os
import random
import re
import select
import socket
import sys
import time
from typing import Any

import frostline_arbiter as ARB
import frostline_forward as FWD
import frostline_forward_lease as FL
import frostline_nsproto as proto

HIGH_MIN = 1024


def refused(why: str, kind: str = "forward") -> Exception:
    e = ARB.N.Refused(why, "forward")
    e.kind = kind  # type: ignore[attr-defined]
    return e


def request(req: dict[str, Any]) -> dict[str, Any]:
    """The four things a forward is, checked as the agent's own parser checks them (frostline_forward.check_spec)."""
    port, ident, device, name = (
        req.get("port"),
        req.get("id"),
        req.get("device"),
        req.get("name"),
    )
    if type(port) is not int or not 1 <= port <= 65535:
        raise refused("a forward's port is a number from 1 to 65535", "usage")
    if not isinstance(ident, str) or not FWD.ID_RE.match(ident):
        raise refused("a forward's id is lower-case letters, digits and -", "usage")
    if device is not None and (
        not isinstance(device, str) or not ARB.DEVICE_RE.match(device)
    ):
        raise refused("a device name is a plain name", "usage")
    if name is not None and (not isinstance(name, str) or not FWD.NAME_RE.match(name)):
        raise refused("a forward's name is a host name", "usage")
    return {
        "port": port,
        "id": ident,
        "device": device,
        "name": name,
        "localhost": bool(req.get("localhost")),
    }


def local_ports() -> list[int]:
    """the ports the kernel itself would pick (net.ipv4.ip_local_port_range, above HIGH_MIN), less the ones an administrator reserved
    (net.ipv4.ip_local_reserved_ports)"""
    try:
        with open("/proc/sys/net/ipv4/ip_local_port_range") as f:
            low, high = (int(x) for x in f.read().split())
    except (OSError, ValueError):
        low, high = 32768, 60999
    low, reserved = max(low, HIGH_MIN), set()
    try:
        with open("/proc/sys/net/ipv4/ip_local_reserved_ports") as f:
            for part in f.read().strip().split(","):
                a, _, b = part.partition("-")
                if a.strip().isdigit():
                    reserved.update(range(int(a), int(b or a) + 1))
    except (OSError, ValueError):
        pass
    return [p for p in range(low, max(high, low) + 1) if p not in reserved]


def bind_marked(addr: str) -> socket.socket:
    """the lease's listener on ADDR:HIGH, HIGH chosen here and bound explicitly: an explicitly bound address and port stay bound
    when the socket is disconnected, so whoever holds the descriptor cannot move it off the pair its admission names (a port the
    kernel picks for ADDR:0 is given back on a disconnect, and the socket can then be bound anywhere). Every port of the range is
    tried, from a random one on, so only a range that is wholly taken refuses, as ADDR:0 does."""
    ports = local_ports()
    start = random.SystemRandom().randrange(len(ports)) if ports else 0
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM | socket.SOCK_CLOEXEC)
    try:
        listener.setsockopt(
            socket.SOL_SOCKET, socket.SO_MARK, FL.SOCKET_MARK
        )  # only root can: the lease's admission asks for it
        for port in ports[start:] + ports[:start]:
            try:
                listener.bind((addr, port))
            except OSError as e:
                if e.errno != errno.EADDRINUSE:
                    raise
                continue
            listener.listen(64)
            return listener
    except OSError as e:
        listener.close()
        raise refused(f"could not listen for the device: {e}", "listen") from e
    listener.close()
    raise refused(
        f"could not listen for the device: every port on {addr} is taken", "listen"
    )


def unit_cgroup_dir(uid: int, unit: str) -> str:
    """The device unit's cgroup folder: in the account's device slice (launch.py DEVICE_SLICE), else directly in app.slice
    where a kit before it launched the unit; the slice's folder when neither is there."""
    manager = f"/sys/fs/cgroup/user.slice/user-{uid}.slice/user@{uid}.service/app.slice"
    folder = f"{manager}/app-frostline.slice/{unit}"
    legacy = f"{manager}/{unit}"
    return legacy if not os.path.isdir(folder) and os.path.isdir(legacy) else folder


def own_unit(uid: int, device: str | None, unit: str) -> bool:
    """A device unit this service started for this member (the slot table), for this device when the supervisor gave a label."""
    for e in ARB._entries():
        if (
            e.get("uid") == uid
            and e.get("unit") == unit
            and (not e.get("device") or e.get("device") == device)
        ):
            return True
    return False


def reply_line(conn: socket.socket, doc: dict[str, Any]) -> None:
    try:
        conn.sendall(json.dumps(doc).encode() + b"\n")
    except OSError:
        pass


def attach_localhost(
    fw: FL.Firewall,
    uid: int,
    spec: dict[str, Any],
    tag: str,
    addr: str,
    high: int,
    unit: str,
) -> str:
    if not re.fullmatch(r"ios-linux-app-[A-Za-z0-9_.@\-]{1,200}\.service", unit):
        raise refused("localhost needs the device's app unit", "usage")
    if not own_unit(uid, spec["device"], unit):
        raise refused(
            "localhost is for a unit this account's device runs",
            "forward-cgroup-pending",
        )
    folder = unit_cgroup_dir(uid, unit)
    if not os.path.isdir(folder):
        raise refused("the device cgroup is not ready", "forward-cgroup-pending")
    rel, _level = FL.check_cgroup(folder.removeprefix("/sys/fs/cgroup"), uid)
    group = FWD.cgroup_id(folder)
    if group is None:
        raise refused("the device cgroup has exited", "forward-cgroup-pending")
    return fw.attach_localhost(tag, rel, group, addr, spec["port"], high)


def op_forward_lease(
    conn: socket.socket, peer: ARB.PeerLike, req: dict[str, Any], fds: list[int]
) -> None:
    ARB.require_member(peer)  # a team box: members only
    if not ARB.N.ns_alive(
        peer.uid
    ):  # a box of one account: the accounts the box was installed for (they have their namespace); no other
        raise refused(
            "a forward is for an account that runs devices here", "permission"
        )
    spec = request(req)
    if not os.access(FL.NFT, os.X_OK):
        raise refused(
            f"this box has no nftables ({FL.NFT}): an installed forward needs it (sudo apt install nftables)",
            "unsupported",
        )
    net0 = ARB.net_of(peer.uid)
    addr = FWD.device_address(net0, peer.uid, spec["device"])
    me = os.getpid()
    start = ARB.N.start_time(me)
    fw = FL.Firewall()
    listener = bind_marked(addr)
    high = listener.getsockname()[1]
    tag: str | None = None
    attached: str | None = None
    try:
        proto.send_frame(
            conn, {"ok": True, "addr": addr, "high": high}, [listener.fileno()]
        )
        conn.setblocking(True)
        buf = b""
        asked = False
        reading = True
        checked = time.monotonic()
        while peer.alive():
            watch = [peer.pidfd] + ([conn] if reading else [])
            ready, _, _ = select.select(watch, [], [], FL.CHECK_S)
            if peer.pidfd in ready:
                break  # the agent is gone: the lease goes with it
            if (
                not ready or time.monotonic() - checked >= FL.CHECK_S
            ):  # a chatty control channel does not postpone the checks
                checked = time.monotonic()
                try:
                    ARB.require_member(
                        peer
                    )  # a member taken off the team loses its lease within one tick
                    if not ARB.N.ns_alive(peer.uid) or ARB.net_of(peer.uid) != net0:
                        break  # no namespace any more, or the registry gave the account another range
                except ARB.N.Refused:
                    break
                if tag:
                    try:  # an nftables reload drops the guard: put it back; rules gone means the forward ends visibly
                        fw.guard_up()
                    except (FL.Refused, OSError):
                        pass
                    if not (
                        fw.present(tag, localhost=attached)
                        if attached
                        else fw.present(tag)
                    ):
                        break
                if not ready:
                    continue
            data = conn.recv(256)
            if not data:
                reading = False  # the agent closed its control channel: it keeps the lease until it ends
                continue
            buf += data
            while buf:
                if not asked:
                    if buf[:1] != b"R":
                        return
                    buf, asked = buf[1:], True
                    try:
                        tag = fw.activate(peer.uid, addr, spec["port"], high, me, start)
                        reply_line(conn, {})
                    except FL.Refused as e:
                        reply_line(conn, {"kind": e.kind, "message": str(e)})
                        return
                    continue
                line, sep, rest = buf.partition(b"\n")
                if not sep:
                    if len(buf) > 256:
                        return
                    break
                buf = rest
                if not spec["localhost"] or tag is None or attached:
                    return
                unit = line.decode(errors="replace").strip()
                unit = unit if unit.endswith(".service") else unit + ".service"
                try:
                    attached = attach_localhost(
                        fw, peer.uid, spec, tag, addr, high, unit
                    )
                    reply_line(conn, {})
                except (FL.Refused, ARB.N.Refused, OSError) as e:
                    reply_line(
                        conn,
                        {
                            "kind": getattr(e, "kind", "forward-firewall"),
                            "message": str(e),
                        },
                    )
    finally:  # the rules go first (DNAT and admission in one transaction), then the listener: nothing may answer in between
        delay, deadline = 0.1, time.monotonic() + 120
        while tag:  # the listener is held until the rules are gone, for as long as two minutes of trying
            try:
                fw.deactivate(tag)
                break
            except (FL.Refused, OSError, ValueError) as e:
                if time.monotonic() > deadline:
                    print(
                        f"frostline-nsd: forward rule {tag} could not be deleted: {e}",
                        file=sys.stderr,
                        flush=True,
                    )
                    break
                time.sleep(delay)
                delay = min(10, delay * 2)
        listener.close()
