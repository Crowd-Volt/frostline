"""The device tree's system-call filter (frostline_seccomp.py): the program checked on a BPF interpreter for every number, on any
architecture, and the real filter checked in a child on arm64 (the pr_check runners and the labs)."""

import ast
import contextlib
import ctypes
import errno
import os
import platform
import struct
import subprocess
import sys
import threading
import unittest
from collections.abc import Mapping
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
import frostline_nsd as N  # noqa: E402
import frostline_seccomp as S  # noqa: E402

AUDIT_ARCH_ARM = 0x40000028  # AArch32 compat
KILL, ALLOW = S.RET_KILL_PROCESS, S.RET_ALLOW
PERM, NOSYS = S.RET_ERRNO | errno.EPERM, S.RET_ERRNO | errno.ENOSYS
CLONE_NEWUSER, CLONE_NEWNET, CLONE_NEWNS, SIGCHLD = 0x10000000, 0x40000000, 0x20000, 17


TARGETED = (  # change the process that a number names
    "prlimit64",
    "sched_setaffinity",
    "sched_setscheduler",
    "setpriority",
    "ioprio_set",
)


def run_bpf(
    prog: bytes,
    nr: int,
    arch: int = S.AUDIT_ARCH_AARCH64,
    arg0: int = 0,
    arg1: int = 0,
    arg2: int = 0,
) -> int:
    """the classic BPF a seccomp filter may use: absolute word loads, the three conditional jumps, ja, and k, ret k"""
    data = struct.pack("<IIQ6Q", nr & 0xFFFFFFFF, arch, 0, arg0, arg1, arg2, 0, 0, 0)
    ins = [struct.unpack("=HBBI", prog[i : i + 8]) for i in range(0, len(prog), 8)]
    pc, acc = 0, 0
    for _ in range(
        len(ins) + 1
    ):  # every jump is forward: a program longer than itself is a bug
        code, jt, jf, k = ins[pc]
        if code == S.LD_W_ABS:
            acc, pc = struct.unpack_from("<I", data, k)[0], pc + 1
        elif code == S.JEQ_K:
            pc += 1 + (jt if acc == k else jf)
        elif code == S.JGE_K:
            pc += 1 + (jt if acc >= k else jf)
        elif code == S.JSET_K:
            pc += 1 + (jt if acc & k else jf)
        elif code == S.ALU_AND_K:
            acc, pc = acc & k, pc + 1
        elif code == S.JA:
            pc += 1 + k
        elif code == S.RET_K:
            return k
        else:
            raise ValueError(f"opcode {code:#x}")
    raise AssertionError("the program did not return")


class PolicyTest(unittest.TestCase):
    def test_every_named_call_has_one_action(self) -> None:
        self.assertFalse(S.ALLOWED & S.DENIED)
        self.assertLessEqual(S.ALLOWED | S.DENIED | {"clone", "clone3"}, set(S.NR))
        self.assertEqual(len(set(S.NR.values())), len(S.NR))
        for call in ("clone", "clone3", "socket", "socketpair", *TARGETED):
            self.assertNotIn(call, S.ALLOWED | S.DENIED)

    def test_the_numbers_are_aarch64s(self) -> None:
        known = {
            "openat": 56,
            "read": 63,
            "clone": 220,
            "execve": 221,
            "seccomp": 277,
            "bpf": 280,
            "clone3": 435,
            "mount": 40,
            "unshare": 97,
            "setns": 268,
            "ptrace": 117,
            "io_uring_setup": 425,
            "landlock_restrict_self": 446,
        }
        self.assertEqual({k: S.NR[k] for k in known}, known)

    def test_the_dangerous_families_are_denied(self) -> None:
        for call in (
            "mount",
            "umount2",
            "pivot_root",
            "unshare",
            "setns",
            "bpf",
            "perf_event_open",
            "keyctl",
            "add_key",
            "ptrace",
            "pidfd_getfd",
            "init_module",
            "finit_module",
            "kexec_load",
            "io_uring_setup",
            "userfaultfd",
            "syslog",
            "open_by_handle_at",
            "fsopen",
            "move_mount",
            "open_tree",
            "chroot",
            "reboot",
            "swapon",
        ):
            self.assertIn(call, S.DENIED, call)

    def test_every_number_gets_its_action(self) -> None:
        prog, table = S.program(), S.actions()
        by_nr = {v: k for k, v in S.NR.items()}
        for nr in list(range(0, 1100)) + [0x7FFFFFFF, 0xFFFFFFFF]:
            want = {
                S.ALLOW: ALLOW,
                S.PERM: PERM,
                S.CLONE: ALLOW,
                S.SOCKET: S.RET_ERRNO | S.EAFNOSUPPORT,
                S.SOCKETPAIR: S.RET_ERRNO | S.EAFNOSUPPORT,
                S.ITSELF: ALLOW,
                S.PRIORITY: ALLOW,
                S.IOPRIO: PERM,  # kind 0 is none of its kinds
            }.get(table.get(nr, S.NOSYS), NOSYS)
            self.assertEqual(run_bpf(prog, nr), want, by_nr.get(nr, nr))

    def test_clone_may_not_make_a_namespace(self) -> None:
        prog, nr = S.program(), S.NR["clone"]
        self.assertEqual(run_bpf(prog, nr, arg0=SIGCHLD), ALLOW)  # fork
        self.assertEqual(
            run_bpf(prog, nr, arg0=0x3D0F00), ALLOW
        )  # pthread_create's flags
        for flag in (
            0x80,
            0x20000,
            0x2000000,
            0x4000000,
            0x8000000,
            0x10000000,
            0x20000000,
            0x40000000,
        ):
            self.assertEqual(run_bpf(prog, nr, arg0=flag | SIGCHLD), PERM, hex(flag))
            self.assertEqual(
                run_bpf(prog, nr, arg0=(0xFFFFFFFF << 32) | flag), PERM, hex(flag)
            )
        self.assertEqual(run_bpf(prog, S.NR["clone3"]), NOSYS)

    def test_socket_takes_four_families(self) -> None:
        prog, nr = S.program(), S.NR["socket"]
        for fam in (1, 2, 10, 16):
            self.assertEqual(run_bpf(prog, nr, arg0=fam), ALLOW, fam)
        for fam in (
            0,
            3,
            17,
            21,
            30,
            38,
            40,
            44,
            255,
            1 << 31,
        ):  # AX25, PACKET, RDS, TIPC, ALG, VSOCK, XDP, ...
            self.assertEqual(
                run_bpf(prog, nr, arg0=fam), S.RET_ERRNO | S.EAFNOSUPPORT, fam
            )

    def test_a_process_changes_only_itself(self) -> None:
        prog, high = S.program(), 0xFFFFFFFF << 32
        for call in ("prlimit64", "sched_setaffinity", "sched_setscheduler"):
            for number in (0, high):  # the kernel reads an int
                self.assertEqual(run_bpf(prog, S.NR[call], arg0=number), ALLOW, call)
            for number in (1, 2, 4321, 1 << 31, 0xFFFFFFFF, high | 7):
                got = run_bpf(prog, S.NR[call], arg0=number)
                self.assertEqual(got, PERM, (call, hex(number)))

    def test_a_priority_is_for_the_caller_or_its_group(self) -> None:
        prog, high = S.program(), 0xFFFFFFFF << 32
        # linux/resource.h: PRIO_PROCESS 0, PRIO_PGRP 1, PRIO_USER 2; linux/ioprio.h: the same three from 1
        for call, first in (("setpriority", 0), ("ioprio_set", 1)):
            nr = S.NR[call]
            for kind in (first, first + 1, high | first):
                self.assertEqual(run_bpf(prog, nr, arg0=kind), ALLOW, (call, kind))
                for number in (1, 4321, 0xFFFFFFFF, high | 7):
                    got = run_bpf(prog, nr, arg0=kind, arg1=number)
                    self.assertEqual(got, PERM, (call, kind, hex(number)))
            for kind in (first - 1, first + 2, 9, 1 << 31):  # a user's, or no kind
                for number in (0, 1000):
                    got = run_bpf(prog, nr, arg0=kind & 0xFFFFFFFFFFFFFFFF, arg1=number)
                    self.assertEqual(got, PERM, (call, kind, number))

    def test_netlink_takes_the_routing_protocol_only(self) -> None:
        prog, nr = S.program(), S.NR["socket"]
        self.assertEqual(run_bpf(prog, nr, arg0=16, arg1=3, arg2=0), ALLOW)
        for protocol in (4, 9, 15, 16, 21, 0xFFFFFFFF):  # sock_diag, audit, uevent ...
            self.assertEqual(
                run_bpf(prog, nr, arg0=16, arg1=3, arg2=protocol),
                S.RET_ERRNO | S.EPROTONOSUPPORT,
                protocol,
            )
        for fam in (1, 2, 10):  # the others' protocols are not looked at
            self.assertEqual(run_bpf(prog, nr, arg0=fam, arg1=1, arg2=6), ALLOW, fam)

    def test_inet_may_not_be_a_packet_socket(self) -> None:
        # the kernel makes socket(AF_INET, SOCK_PACKET) an AF_PACKET socket (af_packet's module and create path)
        prog, nr, refused = S.program(), S.NR["socket"], S.RET_ERRNO | S.EAFNOSUPPORT
        for flags in (
            0,
            0x800,
            0x80000,
            0x80800,
            0xFFFFFFFF00000000,
        ):  # SOCK_NONBLOCK, SOCK_CLOEXEC, a high word
            self.assertEqual(
                run_bpf(prog, nr, arg0=2, arg1=10 | flags), refused, hex(flags)
            )
            for typ in (1, 2, 3, 5):  # stream, datagram, raw, seqpacket
                self.assertEqual(
                    run_bpf(prog, nr, arg0=2, arg1=typ | flags),
                    ALLOW,
                    (typ, hex(flags)),
                )
        for fam in (1, 10, 16):  # only inet turns into packet
            self.assertEqual(run_bpf(prog, nr, arg0=fam, arg1=10), ALLOW, fam)

    def test_socketpair_takes_only_unix(self) -> None:
        # the kernel resolves socketpair's family and runs its create path (module autoload included) before it refuses the pair,
        # so every family socket refuses must be refused here too, and so must inet and netlink, which never make a pair
        prog, nr = S.program(), S.NR["socketpair"]
        self.assertEqual(run_bpf(prog, nr, arg0=1), ALLOW)
        self.assertEqual(
            run_bpf(prog, nr, arg0=(0xFFFFFFFF << 32) | 1), ALLOW
        )  # the kernel reads an int
        for fam in (
            0,
            2,
            10,
            16,
            3,
            17,
            21,
            30,
            38,
            40,
            44,
            45,
            255,
            1 << 31,
        ):  # ... ALG, VSOCK, XDP, MCTP
            self.assertEqual(
                run_bpf(prog, nr, arg0=fam), S.RET_ERRNO | S.EAFNOSUPPORT, fam
            )

    def test_the_denied_set_is_this_one(self) -> None:
        # pinned by name: moving one call to ALLOWED must fail here, not only change what the other tests expect
        self.assertEqual(
            S.DENIED,
            frozenset(
                """acct add_key adjtimex bpf chroot clock_adjtime clock_settime delete_module finit_module fsconfig fsmount fsopen
                fspick init_module io_uring_enter io_uring_register io_uring_setup kcmp kexec_file_load kexec_load keyctl lookup_dcookie
                memfd_secret mount mount_setattr move_mount name_to_handle_at nfsservctl open_by_handle_at open_tree open_tree_attr
                perf_event_open pidfd_getfd pivot_root process_madvise process_mrelease ptrace quotactl quotactl_fd reboot request_key
                setdomainname sethostname setns settimeofday swapoff swapon syslog umount2 unshare userfaultfd vhangup""".split()
            ),
        )

    def test_the_opcodes_are_the_kernels(self) -> None:
        # the interpreter reads them from the module: pin them to linux/bpf_common.h, so a wrong one fails here, not only on arm64
        self.assertEqual(
            (S.LD_W_ABS, S.JEQ_K, S.JGE_K, S.JSET_K, S.JA, S.RET_K, S.ALU_AND_K),
            (
                0x00 | 0x00 | 0x20,
                0x05 | 0x10,
                0x05 | 0x30,
                0x05 | 0x40,
                0x05,
                0x06,
                0x04 | 0x50,
            ),
        )

    def test_another_architecture_ends_the_process(self) -> None:
        prog = S.program()
        for nr in (S.NR["read"], S.NR["mount"], 1000):
            self.assertEqual(run_bpf(prog, nr, arch=AUDIT_ARCH_ARM), KILL)

    def test_a_planted_bad_action_or_a_hole_is_seen(self) -> None:
        # the interpreter is the proof: it must tell a program that lets a denied call through from the real one
        holed = S.actions()
        holed[S.NR["unshare"]] = S.ALLOW
        self.assertEqual(run_bpf(S.program(holed), S.NR["unshare"]), ALLOW)
        self.assertEqual(run_bpf(S.program(), S.NR["unshare"]), PERM)


@unittest.skipUnless(
    sys.platform == "linux" and platform.machine() == "aarch64", "the filter is arm64's"
)
class LiveFilterTest(unittest.TestCase):
    """the real filter in a forked child, as nsd installs it (no_new_privs, then the filter), against a control child without it:
    every call checked here answers differently without the filter, so a filter that did not install fails the test"""

    def child(self, filtered: bool, other: int = 0) -> dict[str, object]:
        """what each call answers in the child; OTHER: a process of this test, which the calls that take a number are aimed at"""
        r, w = os.pipe()
        pid = os.fork()
        if pid == 0:
            out: dict[str, object] = {}
            try:
                os.close(r)
                libc = ctypes.CDLL(None, use_errno=True)
                libc.syscall.restype = ctypes.c_long
                if libc.prctl(38, 1, 0, 0, 0) != 0:
                    raise OSError(ctypes.get_errno(), "no_new_privs")
                if filtered:
                    S.install(libc)

                def call(nr: int, *args: int) -> int:
                    rc = libc.syscall(nr, *[ctypes.c_long(a) for a in args])
                    return 0 if rc >= 0 else ctypes.get_errno()

                out["unshare"] = call(
                    S.NR["unshare"], 0
                )  # no flag: the kernel does nothing and says 0
                out["setns"] = call(S.NR["setns"], -1, 0)  # the kernel: EBADF
                out["perf"] = call(
                    S.NR["perf_event_open"], 0, 0, -1, -1, 0
                )  # the kernel: EFAULT
                out["ptrace"] = call(
                    S.NR["ptrace"], 7, 0x3FFFFFFF, 0, 0
                )  # PTRACE_CONT of no process: the kernel says ESRCH
                out["clone3"] = call(S.NR["clone3"], 0, 0)  # the kernel: EINVAL
                pair = (ctypes.c_int * 2)()
                out["socketpair_inet"] = call(
                    S.NR["socketpair"], 2, 1, 0, ctypes.addressof(pair)
                )  # the kernel runs inet's create, then says EOPNOTSUPP
                out["socket_inet_packet"] = call(
                    S.NR["socket"], 2, 10, 0x300
                )  # the kernel: af_packet's create, then EPERM without CAP_NET_RAW
                out["socketpair_unix"] = call(
                    S.NR["socketpair"], 1, 1, 0, ctypes.addressof(pair)
                )
                out["unlisted"] = call(
                    236, 0, 0, 0, 0, 0
                )  # get_mempolicy, named nowhere in the policy: the kernel says 0
                one = (ctypes.c_ulong * 16)(1)  # a CPU mask that names CPU 0
                size, zero = ctypes.sizeof(one), ctypes.addressof((ctypes.c_int * 1)())
                least = (ctypes.c_ulong * 2)()  # an rlimit
                low = (3 << 13) | 7  # the idle disk class
                batch, core = 3, 4  # SCHED_BATCH, RLIMIT_CORE
                for who, number in (("own", 0), ("other", other)):
                    out[f"affinity_{who}"] = call(
                        S.NR["sched_getaffinity"], 0, size, ctypes.addressof(one)
                    ) or call(
                        S.NR["sched_setaffinity"], number, size, ctypes.addressof(one)
                    )
                    out[f"scheduler_{who}"] = call(
                        S.NR["sched_setscheduler"], number, batch, zero
                    )
                    out[f"limit_{who}"] = call(
                        S.NR["prlimit64"], number, core, ctypes.addressof(least), 0
                    )
                    out[f"priority_{who}"] = call(S.NR["setpriority"], 0, number, 19)
                    out[f"disk_{who}"] = call(S.NR["ioprio_set"], 1, number, low)
                # a thread that names itself by its number is refused as well: the filter cannot tell whose the number is. The Metal
                # driver's shader cache thread asks so for the batch scheduler, takes the no and writes its cache all the same
                me = libc.syscall(S.NR["gettid"])
                out["scheduler_by_number"] = call(
                    S.NR["sched_setscheduler"], me, batch, zero
                )
                out["audit"] = call(S.NR["socket"], 16, 3, 9)
                out["routes"] = call(S.NR["socket"], 16, 3, 0)
                t = threading.Thread(target=lambda: out.__setitem__("thread", True))
                t.start()  # glibc's pthread_create tries clone3, takes ENOSYS and uses clone
                t.join()
                kid = os.fork()
                if kid == 0:
                    os.execv("/bin/true", ["true"])
                out["fork_exec"] = os.waitstatus_to_exitcode(os.waitpid(kid, 0)[1])
            except BaseException as e:  # noqa: BLE001
                out["error"] = repr(e)
            os.write(w, repr(out).encode())
            os._exit(0)
        os.close(w)
        with os.fdopen(r, "rb") as f:
            raw = f.read()
        _, status = os.waitpid(pid, 0)
        self.assertEqual(os.waitstatus_to_exitcode(status), 0)
        return ast.literal_eval(raw.decode())

    def test_the_filter_refuses_what_it_names_and_runs_the_rest(self) -> None:
        want = {
            "unshare": errno.EPERM,
            "setns": errno.EPERM,
            "perf": errno.EPERM,
            "ptrace": errno.EPERM,
            "clone3": errno.ENOSYS,
            "socketpair_inet": errno.EAFNOSUPPORT,
            "socket_inet_packet": errno.EAFNOSUPPORT,
            "socketpair_unix": 0,
            "unlisted": errno.ENOSYS,
            "thread": True,
            "fork_exec": 0,
        }
        ways = ("affinity", "scheduler", "limit", "priority", "disk")
        want.update({f"{way}_own": 0 for way in ways})
        want.update({f"{way}_other": errno.EPERM for way in ways})
        want.update(audit=errno.EPROTONOSUPPORT, routes=0)
        want.update(scheduler_by_number=errno.EPERM)
        answers = []
        for filtered in (True, False):
            other = subprocess.Popen(["/bin/sleep", "60"])
            try:
                answers.append(self.child(filtered, other.pid))
                changed = os.sched_getscheduler(other.pid) != os.SCHED_OTHER
                self.assertEqual(changed, not filtered, "the other process")
            finally:
                other.kill()
                other.wait()
        on, off = answers
        self.assertEqual(on, want)
        self.assertNotIn("error", off)
        self.assertEqual(off["socketpair_unix"], 0)
        for call in (
            "unshare",
            "setns",
            "perf",
            "ptrace",
            "clone3",
            "socketpair_inet",
            "socket_inet_packet",
            "unlisted",
            "audit",
            "scheduler_by_number",
            *(f"{way}_other" for way in ways),
        ):
            self.assertNotEqual(
                off[call],
                want[call],
                f"{call}: the control child answers the same without the filter",
            )


class NsdInstallsItTest(unittest.TestCase):
    """nsd installs the filter on a tree, as the last step before exec, and on nothing else"""

    def steps(self, kind: str) -> list[str]:
        order: list[str] = []
        spawn = object.__new__(N.Spawn)
        spawn.kind, spawn.peer, spawn.fds, spawn.limits, spawn.oom, spawn.umask = (
            kind,
            mock.Mock(),
            [0, 1, 2],
            {},
            None,
            0o022,
        )
        spawn.origin, spawn.env, spawn.tree_env, spawn.grouplist = "", {}, {}, []
        spawn.cwd = spawn.stdout = spawn.stderr = spawn.cwd_hint = None
        spawn.argv = ["/usr/bin/python3"]
        note = lambda name: lambda *a, **k: order.append(name)  # noqa: E731
        patches = {
            "cgroup_procs_of": lambda p: os.devnull,
            "join_ns": note("join_ns"),
            "read_record": lambda u: {"real_state": "/s"},
            "mount": note("mount"),
            "become": note("become"),
            "hide_state_and_home": note("hide"),
            "prepare_tree": lambda *a: [],
            "drop_all_caps": note("drop_caps"),
            "place_fds": note("place_fds"),
            "cap_sets": lambda: {
                k: 0 for k in ("CapInh", "CapPrm", "CapEff", "CapAmb", "CapBnd")
            },
            "apply_redirects": note("redirects"),
        }
        with (
            contextlib_patches(patches),
            mock.patch.object(N, "_libc") as libc,
            mock.patch.object(N.os, "unshare", note("unshare")),
            mock.patch.object(N.os, "umask", note("umask")),
            mock.patch.object(N.os, "chdir", note("chdir")),
            mock.patch.object(N.frostline_seccomp, "install", note("seccomp")),
            mock.patch.object(N.os, "execve", note("execve")),
        ):
            libc.prctl.side_effect = note("nnp")
            spawn.run(1000, 1000, "someone", "/home/someone", 2)
        return order

    def test_a_tree_gets_the_filter_last(self) -> None:
        order = self.steps("tree")
        self.assertEqual(order[-2:], ["seccomp", "execve"])
        self.assertLess(order.index("nnp"), order.index("seccomp"))
        self.assertLess(order.index("redirects"), order.index("seccomp"))

    def test_nothing_else_gets_it(self) -> None:
        for kind in ("supervise", "core", "enter"):
            self.assertNotIn("seccomp", self.steps(kind), kind)


class InstallRefusesCleanlyTest(unittest.TestCase):
    """install() reports a filter it cannot put in place as an OSError with a real errno, so nsd refuses the spawn instead of
    exec'ing a child the filter would kill on its first call"""

    def test_another_machine_is_refused_before_the_kernel_is_asked(self) -> None:
        for machine in (
            "x86_64",
            "riscv64",
            "armv8l",
        ):  # armv8l: an arm64 kernel under a linux32 personality
            libc = mock.Mock()
            with mock.patch.object(S.platform, "machine", return_value=machine):
                with self.assertRaises(OSError) as cm:
                    S.install(libc)
            self.assertEqual(cm.exception.errno, errno.ENOSYS, machine)
            libc.syscall.assert_not_called()

    def test_a_thread_that_could_not_take_it_is_a_refusal_with_an_errno(self) -> None:
        libc = mock.Mock()
        libc.syscall.return_value = (
            4321  # TSYNC: the id of the thread that failed, errno untouched
        )
        with mock.patch.object(S.platform, "machine", return_value="aarch64"):
            with self.assertRaises(OSError) as cm:
                S.install(libc)
        self.assertEqual(cm.exception.errno, errno.EAGAIN)
        self.assertIn("4321", str(cm.exception))


def contextlib_patches(patches: Mapping[str, object]) -> contextlib.ExitStack:
    stack = contextlib.ExitStack()
    for name, value in patches.items():
        stack.enter_context(mock.patch.object(N, name, value))
    return stack


if __name__ == "__main__":
    unittest.main()
