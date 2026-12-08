"""Canary RED-20261125T021049Z: two devices at once, and the second device's private DNS-SD daemon refused to start.

Each device's mdnsd (a Linux build of mDNSPosix) binds host UDP/5353 so that the kernel shares the port. serve.py refuses
only a listener that is not a Frostline daemon. Since #1467 every launch tree is its own Landlock domain. Landlock's ptrace
rule then denies /proc/PID/fd and /proc/PID/exe of another tree's process, even for the same uid. A background cache device's
daemon looked foreign, so the foreground launch failed with "UDP port 5353 (mDNS) is held by another program".

These tests run real processes in real sibling Landlock domains. A compiled stub stands in for the daemon (same argv and
executable path as a per-launch build) and holds a UDP socket on a free port.
"""

import ctypes
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
SERVE = REPO / "runtime/arm-dnssd/serve.py"

STUB_C = r"""
#include <netinet/in.h>
#include <stdlib.h>
#include <sys/socket.h>
#include <unistd.h>
int main(void) {
    int s = socket(AF_INET, SOCK_DGRAM, 0), one = 1;
    setsockopt(s, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
    setsockopt(s, SOL_SOCKET, SO_REUSEPORT, &one, sizeof one);
    struct sockaddr_in a = {0};
    a.sin_family = AF_INET;
    a.sin_port = htons(atoi(getenv("STUB_PORT")));
    if (bind(s, (struct sockaddr *)&a, sizeof a)) return 3;
    if (write(1, "ready\n", 6) != 6) return 4;
    pause();
    return 0;
}
"""

# Run in the child between fork and exec: a Landlock domain of its own (any ABI; reads stay allowed beneath /).
ENTER_DOMAIN = r"""
import ctypes, os, struct
lc = ctypes.CDLL(None, use_errno=True)
READ_FILE = 1 << 2
if lc.prctl(38, 1, 0, 0, 0):
    raise OSError(ctypes.get_errno(), 'no_new_privs')
attr = ctypes.c_uint64(READ_FILE)
fd = lc.syscall(444, ctypes.byref(attr), ctypes.c_size_t(8), ctypes.c_uint(0))
if fd < 0:
    raise OSError(ctypes.get_errno(), 'landlock_create_ruleset')
root = os.open('/', os.O_PATH | os.O_DIRECTORY)
rule = ctypes.create_string_buffer(struct.pack('=Qi', READ_FILE, root), 12)
if lc.syscall(445, fd, 1, rule, 0) or lc.syscall(446, fd, 0):
    raise OSError(ctypes.get_errno(), 'landlock rule/restrict')
os.close(root)
os.close(fd)
"""

CHECK = r"""
import importlib.util, json, os, sys
from pathlib import Path
spec = importlib.util.spec_from_file_location('serve', sys.argv[1])
serve = importlib.util.module_from_spec(spec)
spec.loader.exec_module(serve)
listeners = serve.multicast_listeners(int(sys.argv[2]))
foreign, shared = serve.shared_port_check(listeners)
try:
    os.readlink('/proc/%s/exe' % sys.argv[3])
    exe_readable = True
except PermissionError:
    exe_readable = False
print(json.dumps({'listeners': listeners, 'foreign': foreign, 'shared': shared, 'exe_readable': exe_readable}))
"""


def landlock_abi() -> int:
    lc = ctypes.CDLL(None, use_errno=True)
    return lc.syscall(
        444, None, ctypes.c_size_t(0), ctypes.c_uint(1)
    )  # LANDLOCK_CREATE_RULESET_VERSION


def enter_domain() -> None:
    exec(ENTER_DOMAIN, {})


def free_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("0.0.0.0", 0))
        return s.getsockname()[1]


class HiddenProc(unittest.TestCase):
    """#2134: under /proc hidepid a device sees no other device's daemon, so a listener it cannot name is recorded, not refused."""

    def check(self, mountinfo: str, uid: int | None = None) -> tuple[list, dict]:
        import importlib.util

        spec = importlib.util.spec_from_file_location("serve_hidepid", SERVE)
        assert spec is not None and spec.loader is not None
        serve = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(serve)
        proc = Path(tempfile.mkdtemp(prefix="fakeproc-"))
        self.addCleanup(shutil.rmtree, proc, True)
        (proc / "self").mkdir()
        (proc / "self/mountinfo").write_text(mountinfo)
        listener = {
            "address": "0.0.0.0:5353",
            "inode": "4242",
            "uid": str(os.getuid() if uid is None else uid),
        }
        return serve.shared_port_check([listener], proc)

    def test_hidden_listeners_are_recorded_not_refused(self) -> None:
        line = "22 1 0:21 / /proc rw,relatime shared:12 - proc proc rw,gid=986,hidepid=invisible\n"
        foreign, record = self.check(line)
        self.assertEqual(foreign, [])
        self.assertEqual(
            [x["inode"] for x in record["host_udp5353_unattributed"]], ["4242"]
        )

    def test_a_system_account_s_hidden_listener_stays_foreign(self) -> None:
        """hidepid hides other accounts' daemons, not /proc/net/udp's uid: root's or a system service's responder (avahi,
        resolved) is still refused; only an account's own or another regular account's (a team member's device) is kept"""
        line = (
            "22 1 0:21 / /proc rw,relatime shared:12 - proc proc rw,hidepid=invisible\n"
        )
        for uid in {0, 107, 999, 61184, 65534} - {os.getuid()}:
            foreign, _ = self.check(line, uid)
            self.assertEqual([x["inode"] for x in foreign], ["4242"], uid)
        for uid in (
            1001,
            1_668_400_001,
        ):  # a local account, a directory-service account
            self.assertEqual(self.check(line, uid)[0], [], uid)

    def test_only_the_proc_mounted_last_counts(self) -> None:
        host = "22 1 0:21 / /proc rw,relatime shared:12 - proc proc rw,gid=986,hidepid=invisible\n"
        tree = "90 80 0:55 / /proc rw,relatime - proc proc rw\n"
        side = "91 80 0:56 / /run/x rw,relatime - proc proc rw,hidepid=invisible\n"
        self.assertEqual(len(self.check(host + tree)[0]), 1)
        self.assertEqual(len(self.check(tree + side)[0]), 1)
        self.assertEqual(self.check(tree + host)[0], [])

    def test_without_hidepid_an_unnamed_listener_stays_foreign(self) -> None:
        for opts in ("rw", "rw,hidepid=off", "rw,hidepid=0"):
            foreign, _ = self.check(
                f"22 1 0:21 / /proc rw,relatime shared:12 - proc proc {opts}\n"
            )
            self.assertEqual([x["inode"] for x in foreign], ["4242"], opts)


@unittest.skipUnless(
    sys.platform == "linux" and shutil.which("cc"), "needs Linux and a C compiler"
)
class SharedUdp5353(unittest.TestCase):
    def setUp(self) -> None:
        if landlock_abi() < 1:
            self.skipTest("Landlock is not enabled on this kernel")
        self.root = Path(tempfile.mkdtemp(prefix="dnssd-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.stub = self.root / "arm-dnssd/task7-dn-0123abcd/product/bin/mdnsd"
        self.stub.parent.mkdir(parents=True)
        (self.root / "stub.c").write_text(STUB_C)
        subprocess.run(
            ["cc", "-O1", "-o", str(self.stub), str(self.root / "stub.c")],
            check=True,
            capture_output=True,
        )
        self.port = free_udp_port()
        self.env = {
            "PATH": "/usr/bin:/bin",
            "STUB_PORT": str(self.port),
            "ARM_RUNTIME_OUTPUT_ROOT": str(self.root),
        }

    def hold(self, argv: list[str], domain: bool = True) -> subprocess.Popen[bytes]:
        """A process holding UDP self.port: argv[0] is the program, run in its own Landlock domain when DOMAIN."""
        p = subprocess.Popen(
            argv,
            executable=argv[0],
            env=self.env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            preexec_fn=enter_domain if domain else None,
        )
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        assert p.stdout is not None
        self.assertEqual(p.stdout.readline(), b"ready\n")
        return p

    def check(self, holder: subprocess.Popen[bytes], domain: bool = True) -> dict:
        out = subprocess.run(
            [
                sys.executable,
                "-I",
                "-c",
                CHECK,
                str(SERVE),
                str(self.port),
                str(holder.pid),
            ],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=60,
            preexec_fn=enter_domain if domain else None,
        )
        self.assertEqual(out.returncode, 0, out.stderr)
        result = json.loads(out.stdout)
        self.assertTrue(
            result["listeners"], "the holder's socket is not in /proc/net/udp"
        )
        return result

    def test_sibling_device_daemon_shares_the_port(self) -> None:
        """The canary shape: the daemon and the new launch are in sibling Landlock domains (two device trees)."""
        daemon = self.hold([str(self.stub), "-debug"])
        got = self.check(daemon)
        self.assertFalse(
            got["exe_readable"],
            "precondition: a sibling domain cannot read the daemon's /proc links",
        )
        self.assertEqual(got["foreign"], [])
        self.assertEqual(got["shared"]["host_udp5353_frostline_uids"], [os.getuid()])
        self.assertEqual(got["shared"]["host_udp5353_frostline_daemons"], [])

    def test_readable_daemon_is_named_by_socket(self) -> None:
        """Outside any domain the daemon's sockets stay attributed exactly (L4-0097), not by uid."""
        daemon = self.hold([str(self.stub), "-debug"])
        got = self.check(daemon, domain=False)
        self.assertTrue(got["exe_readable"])
        self.assertEqual(got["foreign"], [])
        self.assertEqual(
            got["shared"],
            {
                "host_udp5353_frostline_daemons": [daemon.pid],
                "host_udp5353_frostline_uids": [],
            },
        )

    def test_other_program_in_a_sibling_domain_stays_foreign(self) -> None:
        """The same socket held by a program that is not a Frostline daemon (other argv) is still refused."""
        other = self.root / "responder"
        shutil.copy2(self.stub, other)
        holder = self.hold([str(other), "-debug"])
        got = self.check(holder)
        self.assertEqual(
            [x["inode"] for x in got["foreign"]], [x["inode"] for x in got["listeners"]]
        )

    def test_main_uses_the_shared_port_check(self) -> None:
        """serve.py's refusal is decided by shared_port_check (the function these tests drive)."""
        self.assertIn(
            "foreign, shared = shared_port_check(listeners)", SERVE.read_text()
        )


if __name__ == "__main__":
    unittest.main()
