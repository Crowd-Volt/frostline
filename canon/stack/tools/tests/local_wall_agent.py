"""One side of the localhost wall's test (test_local_wall.py): a process in a cgroup of its own, in the test's private user and network
namespace. It reads one JSON command a line and answers with one: serve, dial, and for the machine's side the wall itself.

argv: TOOLS (the folder the modules are imported from), a scratch folder for the lock and the state."""

import json
import os
import re
import socket
import subprocess
import sys
import time

sys.dont_write_bytecode = True
sys.path.insert(0, sys.argv[1])
import frostline_forward_lease as FL  # noqa: E402

FL.LAUNCH_UNIT = re.compile(r"frostline-test-phone-[a-z0-9-]+\.scope")
wall = FL.LocalWall(
    lock=os.path.join(sys.argv[2], "lock"), state=os.path.join(sys.argv[2], "state")
)
KINDS = {"tcp": socket.SOCK_STREAM, "udp": socket.SOCK_DGRAM}
held: list[socket.socket] = []


def family(addr: str) -> int:
    return socket.AF_INET6 if ":" in addr else socket.AF_INET


def serve(addr: str, port: int, kind: str = "tcp") -> int:
    s = socket.socket(family(addr), KINDS[kind])
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind((addr, port))
    if kind == "tcp":
        s.listen(64)
    held.append(s)
    return int(s.getsockname()[1])


def dial(addr: str, port: int, kind: str = "tcp") -> str:
    """what a new connection met: "connected", or the error; a datagram counts as connected when the socket there got it. "slow" is
    added when it took over half a second."""
    start = time.monotonic()
    with socket.socket(family(addr), KINDS[kind]) as c:
        c.settimeout(2)
        try:
            c.connect((addr, port))
            if kind == "udp":  # what came back for the first datagram meets the second
                c.send(b"x")
                time.sleep(0.02)
                c.send(b"x")
            got = "connected"
        except OSError as e:
            got = type(e).__name__
    return got + (" slow" if time.monotonic() - start > 0.5 else "")


def received(port: int) -> int:
    """how many datagrams wait at this side's UDP socket on PORT"""
    n = 0
    for s in held:
        if s.type == socket.SOCK_DGRAM and s.getsockname()[1] == port:
            s.setblocking(False)
            while True:
                try:
                    s.recv(9)
                    n += 1
                except BlockingIOError:
                    break
    return n


def answer(port: int) -> str:
    """A server in the device answers a datagram of the machine's: from its own socket, to where it came from."""
    s = next(
        s for s in held if s.type == socket.SOCK_DGRAM and s.getsockname()[1] == port
    )
    s.settimeout(2)
    _, sender = s.recvfrom(9)
    s.sendto(b"y", sender)
    return "sent"


def ask(addr: str, port: int) -> str:
    """one datagram, and whether its answer came"""
    with socket.socket(family(addr), socket.SOCK_DGRAM) as c:
        c.settimeout(2)
        c.connect((addr, port))
        c.send(b"x")
        print(json.dumps("asked"), flush=True)
        try:
            return c.recv(9).decode()
        except OSError as e:
            return type(e).__name__


def forward(addr: str, port: int) -> int:
    """a listener as a forward's lease holds it: on the forward's address, with the mark that its admission asks for"""
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_MARK, FL.SOCKET_MARK)
    s.bind((addr, 0))
    s.listen(8)
    held.append(s)
    high = int(s.getsockname()[1])
    fw = FL.Firewall(lock=wall.lock)
    fw.activate(1001, addr, port, high, os.getpid(), FL.FWD._pid_start(os.getpid()))
    return high


def attach(cgroup: str, addr: str, port: int, high: int) -> None:
    """the device's own localhost:PORT leads to that forward (`net forward --localhost`)"""
    fw = FL.Firewall(lock=wall.lock)
    tag = next(x for chain, _, x in fw.rules() if chain == "fwd_nat" and addr in x)
    group = cgroup.strip("/")
    inode = os.stat(FL.CG_ROOT + "/" + group).st_ino
    fw.attach_localhost(tag, group, inode, addr, port, high)


def container(addr: str, port: int) -> None:
    """a server on ADDR in a network namespace of its own, joined to this one"""
    p = subprocess.Popen(
        ["unshare", "-n", sys.executable, "-I", "-c", CONTAINER, addr, str(port)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    containers.append(p)  # it ends when this side's end of its stdin closes
    assert p.stdin and p.stdout
    p.stdout.readline()
    ip("link", "add", "c0", "type", "veth", "peer", "name", "c1", "netns", str(p.pid))
    ip("link", "set", "c0", "up")
    ip("route", "add", addr, "dev", "c0", "src", "192.0.2.9")
    p.stdin.write("go\n")
    p.stdin.flush()
    p.stdout.readline()


CONTAINER = """
import socket, subprocess, sys
print(flush=True)
sys.stdin.readline()
ip = lambda *w: subprocess.run(["ip", *w], check=True)
ip("addr", "add", sys.argv[1] + "/32", "dev", "c1")
ip("link", "set", "c1", "up")
ip("route", "add", "192.0.2.9", "dev", "c1")
s = socket.create_server((sys.argv[1], int(sys.argv[2])), backlog=64)
print(flush=True)
sys.stdin.read()
"""
containers: list["subprocess.Popen[str]"] = []


def nft(*lines: str) -> None:
    wall.run(["-f", "-"], "\n".join(lines) + "\n")


def count_marked_answers() -> None:
    chain = "look { type filter hook output priority 300; }"
    rule = "look ct state established ct mark != 0 counter name marked"
    nft("add table inet seen", "add counter inet seen marked")
    nft("add chain inet seen " + chain, "add rule inet seen " + rule)


def marked_answers() -> int:
    """how many packets of connections that go on carried a mark"""
    rows = wall._listing(["-j", "list", "counters", "table", "inet", "seen"])
    return int(next(x["counter"]["packets"] for x in rows if "counter" in x))


def hold(cgroup: str | None = None, own: bool | None = None) -> bool | str:
    """a tick, a start that asks for a localhost of its own, or (own=False) one that does not"""
    try:
        return wall.hold(cgroup, cgroup is not None if own is None else own)
    except FL.Refused as e:
        return str(e)


def lose(what: str | None = None) -> None:
    """the file that says what each device was told, gone or with WHAT in it"""
    os.unlink(wall.state)
    if what is not None:
        with open(wall.state, "w") as f:
            f.write(what)


def asked(cgroup: str) -> tuple[bool, list[tuple[str, int, str]]]:
    return wall.asked(cgroup)


def there() -> tuple[str, dict[str, int]] | None:
    return wall.there()


def ip(*words: str) -> None:
    subprocess.run(["ip", *words], check=True)


with open("/proc/self/cgroup") as f:
    print(json.dumps([os.getpid(), f.read().strip().partition("::")[2]]), flush=True)
VERBS = {
    f.__name__: f
    for f in (
        serve,
        dial,
        received,
        answer,
        ask,
        forward,
        lose,
        attach,
        container,
        nft,
        count_marked_answers,
        marked_answers,
        hold,
        asked,
        there,
        ip,
    )
}
for line in sys.stdin:
    verb, args = json.loads(line)
    print(json.dumps(VERBS[verb](*args)), flush=True)
