"""lab 5 r18: the fixes for security review 9 of #797 and the H2 refusal of #791."""

import array
import os
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
import frostline_forward as F  # noqa: E402
import frostline_fwdnames as FN  # noqa: E402
from test_forward_names_r17 import Daemon, read_reply, request  # noqa: E402


def nfds():
    """pipe descriptors open in this process: what the tests pass to the hook (other tests' sockets come and go)"""
    n = 0
    for f in os.listdir("/proc/self/fd"):
        try:
            n += os.readlink("/proc/self/fd/" + f).startswith("pipe:")
        except OSError:
            pass
    return n


def connections_from_this_process(listener: socket.socket) -> int:
    """how many of the connections waiting on listener this process made. The hook's threads are this process. Any other
    process of the box can find a listening socket and connect to it: the Go jail suite's one-layer probes connected to
    every one in /proc/net/unix, and a check that ran them beside this file failed here with a connection that was not
    the hook's. (A hook that one day connected from a child process would need that child counted here.)"""
    listener.setblocking(False)  # a connect is queued by the time it returns: nothing is waited for
    mine = 0
    while True:
        try:
            c, _ = listener.accept()
        except BlockingIOError:
            return mine
        with c:
            cred = c.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
            mine += struct.unpack("3i", cred)[0] == os.getpid()


def connect_from_another_process(path: str) -> None:
    code = "import socket,sys; socket.socket(socket.AF_UNIX).connect(sys.argv[1])"
    subprocess.run([sys.executable, "-I", "-c", code, path], check=True, timeout=30)


def lookup(path, name=b"x.example"):
    c = socket.socket(socket.AF_UNIX)
    c.settimeout(3)
    try:
        c.connect(path)
        c.sendall(request(FN.OP_ADDRINFO, name, proto=1))
        if len(c.recv(4)) < 4:
            return None
        r = read_reply(c)
        return socket.inet_ntoa(r["rdata"]) if r["rdata"] else "none"
    except OSError:
        return None
    finally:
        c.close()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.prefix = os.path.join(self.tmp.name, "A")
        self.run = os.path.join(self.prefix, "var/run")
        os.makedirs(self.run)
        self.path = os.path.join(self.run, "mDNSResponder")
        self.daemon = Daemon(self.path)
        self.names = {"api.example.test": "127.150.1.2"}
        self.lock = os.path.join(self.tmp.name, "lockA")

    def hook(self, prefix=None, lock=None):
        h = FN.NameHook(prefix or self.prefix, lambda: self.names, lock or self.lock)
        self.addCleanup(h.stop)
        return h


class Links(Base):
    """N1, N2: device code can write the folder the hook works in"""

    def test_run_folder_that_is_a_link_to_another_device_is_refused(self):
        other = os.path.join(self.tmp.name, "C")
        os.makedirs(os.path.join(other, "var"))
        os.symlink(self.run, os.path.join(other, "var/run"))
        why = self.hook(other, os.path.join(self.tmp.name, "lockC")).start()
        self.assertIn("not a plain folder", why)
        self.assertEqual(sorted(os.listdir(self.run)), ["mDNSResponder"])
        self.assertEqual(
            lookup(self.path, b"api.example.test"), "10.9.8.7"
        )  # the other device still asks its own daemon

    def test_var_as_any_other_link_is_refused_and_the_runtime_link_is_walked(self):
        other = os.path.join(self.tmp.name, "C")
        os.makedirs(other)
        os.symlink(os.path.join(self.prefix, "var"), os.path.join(other, "var"))
        self.assertIn(
            "not a plain folder",
            self.hook(other, os.path.join(self.tmp.name, "lockC")).start(),
        )
        ok = os.path.join(self.tmp.name, "D")
        os.makedirs(os.path.join(ok, "private/var/run"))
        os.symlink("private/var", os.path.join(ok, "var"))
        Daemon(os.path.join(ok, "private/var/run/mDNSResponder"))
        self.assertIsNone(self.hook(ok, os.path.join(self.tmp.name, "lockD")).start())

    def test_a_folder_on_another_file_system_is_refused(self):
        fd, dev, why = FN.open_run_dir(self.prefix)
        os.close(fd)
        real = os.fstat
        try:  # the run folder reports another device number than the prefix
            seen = []

            def fake(f):
                st = real(f)
                seen.append(f)
                return (
                    os.stat_result(
                        tuple(st[:2])
                        + (st.st_dev + 1 if len(seen) > 2 else st.st_dev,)
                        + tuple(st[3:])
                    )
                    if len(seen) > 1
                    else st
                )

            os.fstat = fake
            self.assertIn("outside this device", FN.open_run_dir(self.prefix)[2])
        finally:
            os.fstat = real

    def test_no_file_mode_is_ever_changed_and_a_swapped_name_is_not_followed(self):
        victim = os.path.join(self.tmp.name, "victim")
        Path(victim).write_text("x")
        os.chmod(victim, 0o600)
        real_bind = socket.socket.bind

        def bind_then_swap(
            sock, addr
        ):  # the device swaps the fresh socket for a link right after bind
            real_bind(sock, addr)
            if isinstance(addr, str) and addr.endswith(FN.OURS):
                os.unlink(os.path.join(self.run, FN.OURS))
                os.symlink(victim, os.path.join(self.run, FN.OURS))

        socket.socket.bind = bind_then_swap
        try:
            why = self.hook().start()
        finally:
            socket.socket.bind = real_bind
        self.assertIn("changed under the hook", why)
        self.assertEqual(os.stat(victim).st_mode & 0o777, 0o600)
        self.assertFalse(os.path.islink(self.path))
        self.assertEqual(lookup(self.path), "10.9.8.7")  # the device's DNS is untouched
        self.assertNotIn(
            "chmod",
            Path(FN.__file__)
            .read_text()
            .split("class NameHook")[1]
            .split("def _install")[1]
            .split("def _alive")[0],
        )

    def victim(self) -> tuple[str, socket.socket]:
        """a listening socket outside the device folder, which the hook must never connect to"""
        path = os.path.join(self.tmp.name, "elsewhere.sock")
        s = socket.socket(socket.AF_UNIX)
        self.addCleanup(s.close)
        s.bind(path)
        s.listen(socket.SOMAXCONN)  # outsiders never crowd out a connect of the hook's
        return path, s

    def swap_kept_for_a_link(self, to: str) -> None:
        os.unlink(os.path.join(self.run, FN.REAL))
        os.symlink(to, os.path.join(self.run, FN.REAL))

    def test_the_kept_socket_swapped_for_a_link_is_never_connected_to(self) -> None:
        h = self.hook()
        self.assertIsNone(h.start())
        elsewhere, s = self.victim()
        self.swap_kept_for_a_link(elsewhere)
        connect_from_another_process(elsewhere)  # not the hook's: not counted
        self.assertIsNone(
            lookup(self.path)
        )  # a passed-on lookup fails; it does not leave the folder
        self.assertEqual(connections_from_this_process(s), 0)
        with socket.socket(socket.AF_UNIX) as own:  # a connect made here is counted
            own.connect(elsewhere)
            self.assertEqual(connections_from_this_process(s), 1)
        h.stop()
        self.assertTrue(
            os.path.islink(os.path.join(self.run, FN.REAL))
        )  # not this hook's link: left alone

    def test_a_swap_between_the_check_and_the_connect_reaches_the_checked_socket(
        self,
    ) -> None:
        h = self.hook()
        self.assertIsNone(h.start())
        elsewhere, s = self.victim()
        real_connect = socket.socket.connect
        swapped = []

        def swap_then_connect(sock: socket.socket, addr: str) -> None:
            # the worst moment: the hook has opened and checked the kept socket and is about to connect to it
            if str(addr).startswith("/proc/self/fd/") and not swapped:
                swapped.append(addr)
                self.swap_kept_for_a_link(elsewhere)
            return real_connect(sock, addr)

        with patch.object(socket.socket, "connect", swap_then_connect):
            answer = lookup(self.path)
        self.assertEqual(len(swapped), 1)  # the swap happened inside that window
        self.assertEqual(
            answer, "10.9.8.7"
        )  # the daemon's socket, held by descriptor, not what the name says now
        self.assertEqual(connections_from_this_process(s), 0)

    def test_stop_never_unlinks_a_kept_socket_it_did_not_make(self):
        h = self.hook()
        self.assertIsNone(h.start())
        os.unlink(os.path.join(self.run, FN.REAL))
        other = socket.socket(socket.AF_UNIX)
        other.bind(os.path.join(self.run, FN.REAL))  # somebody else's
        os.unlink(self.path)
        Daemon(self.path)  # and the daemon made a new socket
        h.stop()
        self.assertIn(FN.REAL, os.listdir(self.run))
        other.close()


class Descriptors(Base):
    """N4"""

    def setUp(self):
        super().setUp()
        self.h = self.hook()
        self.assertIsNone(self.h.start())
        self.assertEqual(
            lookup(self.path), "10.9.8.7"
        )  # warm: every lazily opened descriptor exists before the count
        self.daemon.seen.clear()
        self.sent0 = self.h.stats["connections"]

    def settle(self, base, conns=None):
        """the pipe count once the hook has taken every connection sent and is idle again"""
        end = time.time() + 20
        while time.time() < end and (
            (
                conns is not None
                and self.h.stats["connections"] + self.h.stats["limited"] < conns
            )
            or self.h.active
            or nfds() > base
        ):
            time.sleep(0.02)
        return nfds()

    def test_cut_short_message_with_a_descriptor_leaks_nothing(self):
        base = nfds()
        for _ in range(50):
            c = socket.socket(socket.AF_UNIX)
            c.connect(self.path)
            r, w = os.pipe()
            msg = request(FN.OP_ADDRINFO, b"x.example", shared=True)
            c.sendmsg(
                [msg[:20]],
                [
                    (
                        socket.SOL_SOCKET,
                        socket.SCM_RIGHTS,
                        array.array("i", [w]).tobytes(),
                    )
                ],
            )
            c.close()
            os.close(r)
            os.close(w)
        self.assertLessEqual(self.settle(base, self.sent0 + 50), base)

    def test_mapped_request_on_its_own_connection_with_a_descriptor_leaks_nothing(self):
        base = nfds()
        for _ in range(50):
            c = socket.socket(socket.AF_UNIX)
            c.settimeout(3)
            c.connect(self.path)
            r, w = os.pipe()
            msg = request(FN.OP_ADDRINFO, b"api.example.test", proto=1)
            c.sendall(msg[:-1])
            c.sendmsg(
                [msg[-1:]],
                [
                    (
                        socket.SOL_SOCKET,
                        socket.SCM_RIGHTS,
                        array.array("i", [w]).tobytes(),
                    )
                ],
            )
            self.assertEqual(c.recv(4), b"\0\0\0\0")
            c.close()
            os.close(r)
            os.close(w)
        self.assertLessEqual(self.settle(base, self.sent0 + 50), base)

    def test_many_descriptors_in_one_message_end_the_connection(self):
        base = nfds()
        c = socket.socket(socket.AF_UNIX)
        c.settimeout(3)
        c.connect(self.path)
        pipes = [os.pipe() for _ in range(6)]
        msg = request(FN.OP_ADDRINFO, b"x.example")
        c.sendmsg(
            [msg],
            [
                (
                    socket.SOL_SOCKET,
                    socket.SCM_RIGHTS,
                    array.array("i", [w for _r, w in pipes]).tobytes(),
                )
            ],
        )
        self.assertEqual(c.recv(4), b"")
        c.close()
        for r, w in pipes:
            os.close(r)
            os.close(w)
        self.assertLessEqual(self.settle(base, self.sent0 + 1), base)
        self.assertEqual(self.h.limits.get("descriptors"), 1)
        self.assertEqual(self.daemon.seen, [])

    def test_connections_are_capped_and_lookups_work_again(self) -> None:
        end = time.time() + 20
        while self.h.active and time.time() < end:
            time.sleep(0.01)
        self.assertEqual(
            self.h.active, 0
        )  # the warm-up connection no longer counts against the cap
        old, FN.MAX_CONNS = FN.MAX_CONNS, 8
        self.addCleanup(setattr, FN, "MAX_CONNS", old)
        held = []
        for _ in range(8):
            c = socket.socket(socket.AF_UNIX)
            c.connect(self.path)
            c.sendall(request(FN.OP_CONNECTION, b""))
            held.append(c)
        end = time.time() + 20
        while self.h.active < 8 and time.time() < end:
            time.sleep(0.01)
        self.assertEqual(self.h.active, 8)
        self.assertIsNone(lookup(self.path))
        self.assertGreaterEqual(self.h.limits.get("connections", 0), 1)
        for c in held:
            c.close()
        end = time.time() + 20
        while self.h.active and time.time() < end:
            time.sleep(0.01)
        self.assertEqual(lookup(self.path, b"api.example.test"), "127.150.1.2")


class FailOpenAndClosed(Base):
    """N5, N6"""

    def killed_hook(self):
        code = (
            "import sys,time; sys.path.insert(0,%r); import frostline_fwdnames as FN; "
            'h=FN.NameHook(%r, lambda: {"api.example.test": "127.150.1.2"}, %r); print(h.start(), flush=True); time.sleep(60)'
            % (os.path.join(HERE, ".."), self.prefix, self.lock)
        )
        ch = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE)
        self.assertEqual(ch.stdout.readline().strip(), b"None")
        self.assertEqual(lookup(self.path, b"api.example.test"), "127.150.1.2")
        os.kill(ch.pid, signal.SIGKILL)
        ch.wait()
        ch.stdout.close()
        self.assertIsNone(
            lookup(self.path)
        )  # the state review 9 N5 measured: no DNS at all

    def test_a_killed_holder_is_repaired_by_any_tick_of_the_device(self):
        self.killed_hook()
        self.assertEqual(FN.repair(self.prefix, self.lock), "repaired")
        self.assertEqual(lookup(self.path), "10.9.8.7")
        self.assertEqual(sorted(os.listdir(self.run)), ["mDNSResponder"])
        self.assertIsNone(FN.repair(self.prefix, self.lock))

    def test_repair_leaves_a_live_hook_alone(self):
        h = self.hook()
        self.assertIsNone(h.start())
        self.assertIsNone(FN.repair(self.prefix, self.lock))
        self.assertTrue(h.installed())

    def test_while_a_named_forward_lives_the_dead_hook_is_taken_over_not_opened(self):
        self.killed_hook()
        self.assertIsNone(FN.repair(self.prefix, self.lock, named_alive=True))
        self.assertIsNone(
            lookup(self.path, b"api.example.test")
        )  # closed, never the daemon's answer
        renames = []
        real = os.rename
        os.rename = lambda a, b, **k: (renames.append((a, b)), real(a, b, **k))[1]
        try:
            h = self.hook()
            self.assertIsNone(h.start())
        finally:
            os.rename = real
        self.assertEqual(
            renames, [(FN.OURS, FN.NAME)]
        )  # one rename: the daemon was never at its path
        self.assertEqual(lookup(self.path, b"api.example.test"), "127.150.1.2")
        self.assertEqual(lookup(self.path), "10.9.8.7")
        h.stop()
        self.assertEqual(lookup(self.path), "10.9.8.7")

    def test_stop_with_leave_keeps_the_path_closed(self):
        h = self.hook()
        self.assertIsNone(h.start())
        h.stop(leave=True)
        self.assertIsNone(lookup(self.path, b"api.example.test"))
        self.assertIn(FN.REAL, os.listdir(self.run))

    def test_shared_connection_request_without_a_descriptor_is_answered_here(self):
        h = self.hook()
        self.assertIsNone(h.start())
        c = socket.socket(socket.AF_UNIX)
        c.settimeout(3)
        c.connect(self.path)
        c.sendall(request(FN.OP_CONNECTION, b""))
        self.assertEqual(c.recv(4), b"\0\0\0\0")
        c.sendall(request(FN.OP_ADDRINFO, b"api.example.test", shared=True, proto=1))
        self.assertEqual(read_reply(c)["rdata"], socket.inet_aton("127.150.1.2"))
        self.assertEqual([op for op, _b, _n in self.daemon.seen], [FN.OP_CONNECTION])


class TeamBoxGate(unittest.TestCase):
    """#791 review 8 H2: on a team box `_forward-agent` refuses unless the guard helper is in the kit and in sudo. No switch."""

    def run_cli(self, guard_rule):
        with tempfile.TemporaryDirectory() as d:
            src = Path(HERE).parent / "frostline_core.py"
            text = src.read_text()
            a = text.index("def cmd_forward_agent(a):")
            b = text.index("\ndef ", a + 10)
            body = text[a:b]
            (Path(d) / "frostline_nsguard.py").write_text(
                ""
            )  # the helper is in the kit; the question is the sudo rule
            ns = {
                "INSTALLED": False,
                "MULTI": True,
                "CALLER": "m1",
                "DEVICE": "m1",
                "Path": Path,
                "sys": sys,
                "os": os,
                "CLI_FILE": str(Path(d) / "frostline_core.py"),
                "AGENT_ROOT": Path(d),
                "STATE": Path(d),
            }

            class Fail(Exception):
                def __init__(self, code, msg, next=None):
                    self.code, self.msg, self.next = code, msg, next

            class Sub:
                DEVNULL = subprocess.DEVNULL
                TimeoutExpired = subprocess.TimeoutExpired

                @staticmethod
                def run(cmd, **k):
                    ns["asked"] = cmd
                    return type("P", (), {"returncode": 0 if guard_rule else 1})()

            ns.update(
                Fail=Fail,
                subprocess=Sub,
                USERS=type("U", (), {"read_owner": staticmethod(lambda p: "m1")}),
                _forward_dir=lambda *a: Path(d) / "forward",
                _forward_session=lambda: None,
            )
            exec(compile(body, "cmd_forward_agent", "exec"), ns)  # noqa: S102  (the function as shipped, with the box around it stubbed)
            fwd = type("FWD", (), {})
            started = []
            fwd.agent = staticmethod(lambda *a, **k: started.append(a) or 0)
            sys.modules["frostline_forward_real"] = sys.modules["frostline_forward"]
            sys.modules["frostline_forward"] = fwd
            real_exit = os._exit
            os._exit = lambda rc: (_ for _ in ()).throw(SystemExit(rc))
            os.environ["FROSTLINE_FORWARD_FDS"] = (
                "3 4"  # the supervisor's listener and lease
            )
            try:
                args = type(
                    "A", (), {"action": "agent", "port": 8081, "id": "x", "name": None}
                )()
                try:
                    ns["cmd_forward_agent"](args)
                except Fail as e:
                    return e, started, ns.get("asked")
                except SystemExit:
                    return None, started, ns.get("asked")
            finally:
                os._exit = real_exit
                os.environ.pop("FROSTLINE_FORWARD_FDS", None)
                sys.modules["frostline_forward"] = sys.modules.pop(
                    "frostline_forward_real"
                )

    def test_refused_without_the_guard_rule(self):
        e, started, asked = self.run_cli(False)
        self.assertEqual(e.code, "unsupported")
        self.assertIn("guard helper", e.msg)
        self.assertEqual(started, [])
        self.assertEqual(asked[:3], ["sudo", "-n", "-l"])

    def test_started_with_it_and_no_environment_switch_exists(self):
        e, started, _asked = self.run_cli(True)
        self.assertIsNone(e)
        self.assertEqual(len(started), 1)
        text = (Path(HERE).parent / "frostline_core.py").read_text()
        self.assertNotIn("FROSTLINE_FORWARD_UNGUARDED", text)


class NamesHidden(unittest.TestCase):
    """I1: status and ps show mapped names to the owner and admins only"""

    def rows(self, caller, admin):
        text = (Path(HERE).parent / "frostline_core.py").read_text()
        a = text.index("def _forward_rows(devdir, rows):")
        body = text[a : text.index("\ndef ", a + 10)]
        ns = {
            "MULTI": True,
            "CALLER": caller,
            "Path": Path,
            "USERS": type(
                "U",
                (),
                {
                    "is_admin": staticmethod(lambda c: admin),
                    "read_owner": staticmethod(lambda p: "m1"),
                },
            ),
        }
        exec(compile(body, "_forward_rows", "exec"), ns)  # noqa: S102
        return ns["_forward_rows"](
            "/x",
            [
                {
                    "id": "443",
                    "reach": "127.150.1.2:443",
                    "name": "sso.corp.internal",
                    "name_mapped": True,
                    "name_why": None,
                    "connections": 3,
                }
            ],
        )

    def test_other_member_sees_no_name(self):
        self.assertEqual(
            self.rows("m2", False),
            [{"id": "443", "reach": "127.150.1.2:443", "connections": 3}],
        )

    def test_owner_and_admin_see_it(self):
        self.assertEqual(self.rows("m1", False)[0]["name"], "sso.corp.internal")
        self.assertEqual(self.rows("boss", True)[0]["name"], "sso.corp.internal")


if __name__ == "__main__":
    unittest.main()
