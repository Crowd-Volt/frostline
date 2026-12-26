"""Run inside `unshare -Urn` (a private user and net namespace: nft works there and touches nothing outside): the real CloudGuard of
frostline_forward_lease against listeners that stand in for a cloud's metadata service. Prints one JSON object: for each step, what a
connection from this process met. Used by test_cloud_guard.py.

argv: TOOLS (the folder the modules are imported from), a scratch folder for the lock."""

import contextlib
import json
import os
import socket
import subprocess
import sys
import time
from unittest import mock

sys.dont_write_bytecode = True
sys.path.insert(0, sys.argv[1])
import frostline_forward_lease as FL  # noqa: E402

V4 = [*FL.CLOUD_V4, "192.0.2.7"]  # the last of each is no cloud's
V6 = [
    "fd00:c1::a9fe:a9fe",
    "fd00:ec2::23",
    "fd00:ec2::254",
    "fd20:ce::254",
    "2001:db8::7",
]
OTHERS = ("192.0.2.7", "2001:db8::7")

subprocess.run(["ip", "link", "set", "lo", "up"], check=True)
for a in V4:
    subprocess.run(["ip", "addr", "add", a + "/32", "dev", "lo"], check=True)
for a in V6:
    subprocess.run(
        ["ip", "-6", "addr", "add", a + "/128", "dev", "lo", "nodad"], check=True
    )
servers = []
for port in (80, 53):
    s = socket.create_server(
        ("::", port), family=socket.AF_INET6, dualstack_ipv6=True, backlog=64
    )
    servers.append(s)
slowest = 0.0


def dial(addr: str, port: int, kind: int = socket.SOCK_STREAM) -> str:
    global slowest
    family = socket.AF_INET6 if ":" in addr else socket.AF_INET
    with socket.socket(family, kind) as c:
        c.settimeout(2)
        start = time.monotonic()
        try:
            c.connect((addr, port))
            if (
                kind == socket.SOCK_DGRAM
            ):  # the answer to a datagram comes to the next call
                c.send(b"x")
                c.recv(1)
            return "connected"
        except ConnectionRefusedError:
            slowest = max(slowest, time.monotonic() - start)
            return "refused"
        except (
            TimeoutError
        ):  # the one thing no step may meet: the others are not waited for
            sys.exit(f"{addr} port {port}: no answer in 2 s")
        except OSError as e:
            return type(e).__name__


def all_of(port: int = 80) -> dict[str, str]:
    """what the cloud addresses answer, as one word when it is the same for all, and what the others answer"""
    got = {a: dial(a, port) for a in V4 + V6}
    cloud = {got[a] for a in got if a not in OTHERS}
    return {
        "cloud": cloud.pop() if len(cloud) == 1 else json.dumps(got),
        "others": "/".join(got[a] for a in OTHERS),
    }


with open("/proc/self/cgroup") as f:
    mine = f.read().strip().partition("::")[2]
other = next(
    "/" + e.name
    for e in sorted(os.scandir(FL.CG_ROOT), key=lambda e: e.name)
    if e.is_dir() and not (mine + "/").startswith("/" + e.name + "/")
)
out: dict[str, object] = {}
with mock.patch.object(FL, "DEVICE_SLICES", "/nonexistent/*"):
    guard = FL.CloudGuard(lock=os.path.join(sys.argv[2], "lock"))
    out["before"] = all_of()
    out["no_device_no_table"] = guard.hold()
    out["made"] = guard.hold(mine)
    out["a_device"] = all_of()
    out["a_device_names"] = all_of(53)
    out["a_device_udp"] = dial("169.254.169.254", 123, socket.SOCK_DGRAM)
    out["a_device_v4_in_v6"] = dial("::ffff:169.254.169.254", 80)
    out["again"] = guard.hold(mine)
    out["a_tick"] = [guard.hold(), all_of()]
    guard.run(["flush", "ruleset"])
    out["flushed"] = all_of()
    # a tick after an nftables reload: the device slices are found again, this group outside them is not
    out["a_tick_after_flush"] = guard.hold()
    with mock.patch.object(FL, "DEVICE_SLICES", FL.CG_ROOT + mine):
        out["a_tick_finds_a_slice"] = [guard.hold(), all_of()["cloud"]]
    guard.run(["flush", "ruleset"])
    out["after_flush"] = guard.hold(mine)
    out["repaired"] = all_of()
    # a chain that lost its rules is not taken for whole
    guard.run(["flush", "chain", "inet", FL.CLOUD_TABLE, "refuse"])
    out["emptied"] = all_of()["cloud"]
    out["after_emptied"] = guard.hold(mine)
    out["repaired_again"] = all_of()["cloud"]
    # a rule somebody else put into the chain is no reason to fail, and is gone after the next change
    guard.run(["insert", "rule", "inet", FL.CLOUD_TABLE, "out", "counter"])
    out["a_foreign_rule"] = [guard.hold(mine), all_of()["cloud"], guard.hold(mine)]
    # an agent of the machine that redirects its address to one of its ports does not open the way
    guard.run(
        ["-f", "-"],
        "add table ip agent\nadd chain ip agent o { type nat hook output priority -100; }\n"
        "add rule ip agent o ip daddr 169.254.170.2 tcp dport 80 redirect to :53\n",
    )
    out["redirected"] = dial("169.254.170.2", 80)
    guard.run(["delete", "table", "inet", FL.CLOUD_TABLE])
    out["redirected_without"] = dial("169.254.170.2", 80)
    guard.run(["delete", "table", "ip", "agent"])
    guard.hold(mine)
    # another kit's list of addresses is replaced by this one's
    with mock.patch.object(FL, "CLOUD_V4", ("169.254.170.2",)):
        guard.hold(mine)
        out["other_list"] = dial("169.254.169.254", 80)
    out["this_list"] = [guard.hold(mine), dial("169.254.169.254", 80)]
    # the account's own programs, in another cgroup than the devices
    guard.run(["flush", "ruleset"])
    out["not_a_device_made"] = guard.hold(other)
    out["not_a_device"] = all_of()
    # a cgroup that is gone, or has come back as another: nothing to refuse, and the table says so
    guard.hold(mine)
    gone = []
    for now in (None, 7):
        with mock.patch.object(FL.FWD, "cgroup_id", return_value=now):
            gone += [guard.hold(), guard.there()]
        guard.hold(mine)
    out["gone"] = gone
    # a table without a device, as an older version of this service left it
    guard.run(["-f", "-"], guard.table({}))
    with mock.patch.object(FL.FWD, "cgroup_id", return_value=None):
        out["empty_goes"] = [guard.hold(), guard.there()]
    # a cgroup folder with a name that the account made up, below one that is there
    named = mine + '" accept ; add table inet other ; #'
    with mock.patch.object(FL.FWD, "cgroup_id", return_value=7):
        try:
            said = str(guard.hold(named))
        except FL.Refused as e:
            said = str(e)
    out["a_name_is_no_rule"] = [said, "other" in guard.run(["list", "tables"])]
for s in servers:
    with contextlib.suppress(OSError):
        s.close()
out["at_once"] = slowest < 0.5
print(json.dumps(out))
