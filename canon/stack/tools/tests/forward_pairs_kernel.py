"""Run inside `unshare -Urn` (a private user and net namespace: nft and SO_MARK work there and touch nothing outside): the real
Firewall of frostline_forward_lease and the real listener of frostline_fwlease, with two members' leases, and what a member can do with
the sockets it holds. Prints one JSON object: for each step, whether a connection was received ("received"), refused ("refused") or
a bind failed ("bind-refused"). Used by test_forward_lease_pairs.py.

argv: TOOLS (the folder the modules are imported from), a scratch folder for the lock."""

import ctypes
import json
import os
import signal
import socket
import subprocess
import sys
import time
from unittest import mock

sys.dont_write_bytecode = True
sys.path.insert(0, sys.argv[1])
import frostline_forward as FWD  # noqa: E402
import frostline_forward_lease as FL  # noqa: E402
import frostline_fwlease as LEASE  # noqa: E402

subprocess.run(["ip", "link", "set", "lo", "up"], check=True)
LIBC = ctypes.CDLL(None, use_errno=True)
ME, START = os.getpid(), FWD._pid_start(os.getpid())
A, B = "127.150.1.1", "127.151.1.1"  # member A's device address, member B's
fw = FL.Firewall(lock=os.path.join(sys.argv[2], "lock"))
fw.guard_up()
out: dict[str, str] = {}


def disconnect(sock: socket.socket) -> None:
    """connect(AF_UNSPEC): what any holder of a TCP socket can do; a port the kernel picked is given back"""
    LIBC.connect(sock.fileno(), (ctypes.c_char * 16)(), 16)


def dial(addr: str, port: int, on: socket.socket) -> str:
    """a device's connection to ADDR:PORT; 'received' when ON accepted it"""
    try:
        c = socket.create_connection((addr, port), timeout=2)
    except OSError:
        return "refused"
    on.settimeout(2)
    try:
        got, _ = on.accept()
        got.close()
        return "received"
    except OSError:
        return "not-received"
    finally:
        c.close()


def move(sock: socket.socket, addr: str, port: int) -> bool:
    """disconnect SOCK and bind it to ADDR:PORT; when the bind is refused, SOCK listens again where it is (disconnecting stopped it)"""
    disconnect(sock)
    try:
        sock.bind((addr, port))
    except OSError:
        sock.listen(8)
        return False
    sock.listen(8)
    return True


la, lb = LEASE.bind_marked(A), LEASE.bind_marked(B)
ta = fw.activate(1001, A, 8081, la.getsockname()[1], ME, START)
tb = fw.activate(1002, B, 8081, lb.getsockname()[1], ME, START)
out["b_own_forward"] = dial(B, 8081, lb)  # B's device reaches B's listener

# A's device connects to A's forward: A holds the accepted connection (it carries the listener's mark), then moves it to B's device
# address on a port B's device dials and that has no rule yet
c = socket.create_connection((A, 8081), timeout=2)
child, _ = la.accept()
out["a_child_moved"] = "moved" if move(child, B, 8082) else "bind-refused"
out["b_unrouted_port_to_a_child"] = (
    dial(B, 8082, child) if out["a_child_moved"] == "moved" else "bind-refused"
)
c.close()

# A moves its lease's listener itself to B's address
out["a_listener_moved"] = "moved" if move(la, B, 8083) else "bind-refused"
out["b_unrouted_port_to_a_listener"] = (
    dial(B, 8083, la) if out["a_listener_moved"] == "moved" else "bind-refused"
)

# B's admitted pair is held by B's listener: no socket of A can be bound there
c3 = socket.create_connection((A, 8081), timeout=2)
child3 = la.accept()[0]
out["a_child_on_b_admitted_pair"] = (
    "moved" if move(child3, B, lb.getsockname()[1]) else "bind-refused"
)
c3.close()

# B's forward ends; a socket of A on B's forward port receives nothing
fw.deactivate(tb)
s2 = (
    socket.create_connection((A, 8081), timeout=2)
    if out["a_listener_moved"] != "moved"
    else None
)
child2 = la.accept()[0] if s2 else None
if child2 is not None and move(child2, B, 8081):
    out["b_ended_forward_to_a_child"] = dial(B, 8081, child2)
else:
    out["b_ended_forward_to_a_child"] = "bind-refused"

# A's lease ends; the listener A keeps receives nothing, at its own pair either
fw.deactivate(ta)
if out["a_listener_moved"] != "moved":
    out["a_kept_listener_after_end"] = dial(A, la.getsockname()[1], la)
else:
    out["a_kept_listener_after_end"] = "moved-away"
out["rules_left"] = str(sum(1 for _c, _h, x in fw.rules() if FL.parse_tag(x)))


def nft(script: str) -> None:
    subprocess.run([FL.NFT, "-f", "-"], input=script, text=True, check=True)


def plain(port: int, marked: bool = False) -> socket.socket:
    """a socket on B's device address, on a port B's device dials: an ordinary one of any account, or MARKED, as a member's moved
    accepted connection is"""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if marked:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_MARK, FL.SOCKET_MARK)
    s.bind((B, port))
    s.listen(8)
    return s


# the three states in which no lease is live: a boot (no table), a flush, a kit switch (the earlier, mark-only guard is in the
# table). Each: what a plain listener on B's address gets before the guard is asserted, then after (what the service does at its
# start and on every tick)
states = {
    "boot": lambda: nft(f"delete table ip {FL.TABLE}\n"),
    "flush": lambda: nft("flush ruleset\n"),
    "kit_switch": lambda: nft(
        f"delete table ip {FL.TABLE}\nadd table ip {FL.TABLE}\n"
        f"add chain ip {FL.TABLE} fwd_nat {{ type nat hook output priority {FL.NAT_PRIORITY}; policy accept; }}\n"
        f"add chain ip {FL.TABLE} fwd_in {{ type filter hook input priority 0; policy accept; }}\n"
        + "".join(
            f'add rule ip {FL.TABLE} fwd_in ip daddr {FL.DEV_RANGE} ct state new {rule} comment "{FL.OLD_GUARD}"\n'
            for rule in (
                f"socket mark != {FL.SOCKET_MARK} meta l4proto != tcp reject",
                f"socket mark != {FL.SOCKET_MARK} reject with tcp reset",
                "meta l4proto != tcp meta l4proto != udp drop",
            )
        )
    ),
}
for n, (state, make) in enumerate(states.items()):
    make()
    squatter = plain(8090 + n, marked=state == "kit_switch")
    out[f"{state}_before_guard"] = dial(B, 8090 + n, squatter)
    fw.guard_up()
    out[f"{state}_after_guard"] = dial(B, 8090 + n, squatter)
    squatter.close()
out["kit_switch_old_guard_left"] = str(
    sum(1 for _c, _h, x in fw.rules() if x == FL.OLD_GUARD)
)

# an old kit's worker adds its guard back after ours while a new lease is live: the next assertion deletes those rules only, and
# the lease keeps running
lc = LEASE.bind_marked(A)
tc = fw.activate(1001, A, 8085, lc.getsockname()[1], ME, START)
nft(
    f'add rule ip {FL.TABLE} fwd_in ip daddr {FL.DEV_RANGE} ct state new drop comment "{FL.OLD_GUARD}"\n'
)
fw.guard_up()
out["lease_kept_through_old_guard_repair"] = "present" if fw.present(tc) else "ended"
out["lease_reached_after_repair"] = dial(A, 8085, lc)
fw.deactivate(tc)

# a lease's worker killed outright (SIGKILL: no finally): its rules stay, its listener is gone, and a member's marked socket can take
# the pair; the service's next tick removes every rule no live worker holds
r, w = os.pipe()
worker = os.fork()
if worker == 0:
    os.close(r)
    lw = LEASE.bind_marked(B)
    tw = fw.activate(
        1002, B, 8086, lw.getsockname()[1], os.getpid(), FWD._pid_start(os.getpid())
    )
    os.write(w, json.dumps([lw.getsockname()[1], tw]).encode())
    time.sleep(600)
    os._exit(0)
os.close(w)
high_w, tag_w = json.loads(os.read(r, 4096))
os.kill(worker, signal.SIGKILL)
os.waitpid(worker, 0)
orphan = plain(
    high_w, marked=True
)  # what a member's moved accepted connection could do
out["dead_worker_pair_before_tick"] = dial(B, 8086, orphan)
fw.guard_up()
out["dead_worker_pair_after_tick"] = dial(B, 8086, orphan)
out["dead_worker_rules_left"] = str(sum(1 for _c, _h, x in fw.rules() if x == tag_w))
orphan.close()

# a listener needs one free port of the range only: with all but one taken, that one is found
squat = [plain_port for plain_port in (40001, 40002)]
held = []
for port in squat:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.152.1.1", port))
    held.append(s)
with mock.patch.object(LEASE, "local_ports", return_value=[40001, 40002, 40003]):
    out["last_free_port_found"] = str(LEASE.bind_marked("127.152.1.1").getsockname()[1])
print(json.dumps(out))
