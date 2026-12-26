"""frostline_seccomp.py: the system-call filter of a device tree.

A device tree (frostline_nsd.py `spawn kind=tree`) runs with no capability, no_new_privs, no supplementary group and Landlock. This
filter is a second layer under those, installed by the service as the last step before it execs the tree, so it holds for the tree
and everything it starts (the runner, darlingserver, mldr, the app, mdnsd, the resident):
  ALLOWED  the calls a device makes: measured on the app board (bpftrace by device unit over the board flows, sec-hardening-01,
           lab 8, 4.38.31), with Darling's own Linux calls (src/kernel LINUX_SYSCALL) and a reviewed set of ordinary calls of the C
           library, Python and Node that the census did not happen to reach (statx, accept4, the scheduler and timer getters, ...).
  DENIED   EPERM whatever a census sees: mounts, namespaces (unshare, setns, clone with a CLONE_NEW* flag), BPF, perf events,
           keyrings, ptrace and the pidfd/handle calls that act like it, module and kexec loading, io_uring, userfaultfd, the kernel
           log, the clock and host name, swap, accounting and quotas.
  itself   prlimit64, sched_setaffinity, sched_setscheduler, setpriority and ioprio_set take the caller itself only (process number 0),
           else EPERM: a device's process sets limits and priorities for itself. A thread that is named by its number is refused too,
           its own among them: a filter cannot tell whose it is. In the kit one caller does that, the thread of the Metal driver
           (Mesa) that writes its shader cache and lowers its own priority: it goes on at the ordinary one.
  socket   unix, inet, inet6 and netlink only; another family, and inet as SOCK_PACKET (the kernel makes that an AF_PACKET
           socket), answers EAFNOSUPPORT. Netlink takes the routing protocol only (0: the network interfaces); another one answers
           EPROTONOSUPPORT. inet's protocol is not checked: it may still load a protocol's module.
  socketpair  unix only; another family answers EAFNOSUPPORT. The kernel resolves the family (loading its module) and runs its
           create path before it refuses a pair, so an unchecked socketpair would reach every family socket refuses.
  clone    allowed without a namespace flag; clone3 answers ENOSYS (its flags are in memory a filter cannot read), so the C library
           falls back to clone. This also keeps a device out of the core's cgroup: CLONE_INTO_CGROUP works through a read-only cgroup
           mount, and the headless listener takes a caller in that cgroup for the core (frostline_tree.refusal).
Not refused, and why: process_vm_readv/writev (darlingserver reads and writes its clients' memory; the kernel's ptrace access check
and Landlock's ptrace scope still apply, so a device reaches only processes of its own tree, and only where Yama's ptrace_scope
allows it), fanotify without permission events, ioctl. Every other number answers ENOSYS, so a call newer than the policy is refused and a caller that probes for it falls back. A call of
another architecture (AArch32 compat) ends the process. arm64 only: the kit's devices run on arm64 hosts.

The program is a binary search over the number line cut into runs of one action, so a call costs about log2(runs) comparisons.
"""

import ctypes
import errno
import platform
import struct

AUDIT_ARCH_AARCH64 = 0xC00000B7
SECCOMP_SET_MODE_FILTER, SECCOMP_FILTER_FLAG_TSYNC = 1, 1
NR_SECCOMP = 277
RET_KILL_PROCESS, RET_ERRNO, RET_ALLOW = 0x80000000, 0x00050000, 0x7FFF0000
EPERM, ENOSYS = 1, 38
# struct seccomp_data: int nr; __u32 arch; __u64 instruction_pointer; __u64 args[6] (little endian: the low word first)
OFF_NR, OFF_ARCH, OFF_ARG0_LO, OFF_ARG1_LO, OFF_ARG2_LO = 0, 4, 16, 24, 32
LD_W_ABS, JEQ_K, JGE_K, JSET_K, JA, RET_K, ALU_AND_K = (
    0x20,
    0x15,
    0x35,
    0x45,
    0x05,
    0x06,
    0x54,
)
# every namespace flag of clone(2): NEWTIME, NEWNS, NEWCGROUP, NEWUTS, NEWIPC, NEWUSER, NEWPID, NEWNET
CLONE_NEW_ANY = (
    0x80
    | 0x20000
    | 0x2000000
    | 0x4000000
    | 0x8000000
    | 0x10000000
    | 0x20000000
    | 0x40000000
)

ALLOW, PERM, NOSYS, CLONE, SOCKET, SOCKETPAIR, ITSELF, PRIORITY, IOPRIO = (
    "allow",
    "eperm",
    "enosys",
    "clone",
    "socket",
    "socketpair",
    "itself",
    "priority",
    "ioprio",
)
# calls that change the process a number names: argument 0 is the number (ITSELF), or a kind with the number behind it in argument 1
# (PRIORITY, IOPRIO: the kinds "a process" and "a process group"; "all of a user" is refused whatever follows). 0 is the caller, or its group
ITSELF_CALLS = ("prlimit64", "sched_setaffinity", "sched_setscheduler")
KINDS = {PRIORITY: (0, 1), IOPRIO: (1, 2)}
# socket(2) families a device uses: AF_UNIX, AF_INET, AF_INET6, AF_NETLINK; any other answers EAFNOSUPPORT (less kernel to reach:
# AF_ALG, AF_VSOCK, AF_PACKET, AF_TIPC, ...), so a caller falls back as on a kernel without that family
SOCKET_FAMILIES = (1, 2, 10, 16)
AF_INET, SOCK_PACKET, SOCK_TYPE_MASK = 2, 10, 0xF
AF_NETLINK, NETLINK_ROUTE = 16, 0
# socketpair(2): only AF_UNIX makes a pair (every other family the device uses answers EOPNOTSUPP after its create path ran)
SOCKETPAIR_FAMILIES = (1,)
EAFNOSUPPORT, EPROTONOSUPPORT = 97, 93

# the aarch64 (asm-generic) numbers of every call this policy names
NR = {
    "setxattr": 5,
    "lsetxattr": 6,
    "fsetxattr": 7,
    "getxattr": 8,
    "lgetxattr": 9,
    "fgetxattr": 10,
    "listxattr": 11,
    "llistxattr": 12,
    "flistxattr": 13,
    "removexattr": 14,
    "lremovexattr": 15,
    "fremovexattr": 16,
    "getcwd": 17,
    "lookup_dcookie": 18,
    "eventfd2": 19,
    "epoll_create1": 20,
    "epoll_ctl": 21,
    "epoll_pwait": 22,
    "dup": 23,
    "dup3": 24,
    "fcntl": 25,
    "inotify_init1": 26,
    "inotify_add_watch": 27,
    "inotify_rm_watch": 28,
    "ioctl": 29,
    "ioprio_set": 30,
    "ioprio_get": 31,
    "flock": 32,
    "mknodat": 33,
    "mkdirat": 34,
    "unlinkat": 35,
    "symlinkat": 36,
    "linkat": 37,
    "renameat": 38,
    "umount2": 39,
    "mount": 40,
    "pivot_root": 41,
    "nfsservctl": 42,
    "statfs": 43,
    "fstatfs": 44,
    "truncate": 45,
    "ftruncate": 46,
    "fallocate": 47,
    "faccessat": 48,
    "chdir": 49,
    "fchdir": 50,
    "chroot": 51,
    "fchmod": 52,
    "fchmodat": 53,
    "fchownat": 54,
    "fchown": 55,
    "openat": 56,
    "close": 57,
    "vhangup": 58,
    "pipe2": 59,
    "quotactl": 60,
    "getdents64": 61,
    "lseek": 62,
    "read": 63,
    "write": 64,
    "readv": 65,
    "writev": 66,
    "pread64": 67,
    "pwrite64": 68,
    "preadv": 69,
    "pwritev": 70,
    "sendfile": 71,
    "pselect6": 72,
    "ppoll": 73,
    "signalfd4": 74,
    "splice": 76,
    "tee": 77,
    "readlinkat": 78,
    "newfstatat": 79,
    "fstat": 80,
    "sync": 81,
    "fsync": 82,
    "fdatasync": 83,
    "sync_file_range": 84,
    "timerfd_create": 85,
    "timerfd_settime": 86,
    "timerfd_gettime": 87,
    "utimensat": 88,
    "acct": 89,
    "capget": 90,
    "personality": 92,
    "exit": 93,
    "exit_group": 94,
    "waitid": 95,
    "set_tid_address": 96,
    "unshare": 97,
    "futex": 98,
    "set_robust_list": 99,
    "nanosleep": 101,
    "getitimer": 102,
    "setitimer": 103,
    "kexec_load": 104,
    "init_module": 105,
    "delete_module": 106,
    "timer_create": 107,
    "timer_gettime": 108,
    "timer_getoverrun": 109,
    "timer_settime": 110,
    "timer_delete": 111,
    "clock_settime": 112,
    "clock_gettime": 113,
    "clock_getres": 114,
    "clock_nanosleep": 115,
    "syslog": 116,
    "ptrace": 117,
    "sched_setscheduler": 119,
    "sched_getscheduler": 120,
    "sched_getparam": 121,
    "sched_setaffinity": 122,
    "sched_getaffinity": 123,
    "sched_yield": 124,
    "sched_get_priority_max": 125,
    "sched_get_priority_min": 126,
    "sched_rr_get_interval": 127,
    "restart_syscall": 128,
    "kill": 129,
    "tkill": 130,
    "tgkill": 131,
    "sigaltstack": 132,
    "rt_sigsuspend": 133,
    "rt_sigaction": 134,
    "rt_sigprocmask": 135,
    "rt_sigpending": 136,
    "rt_sigtimedwait": 137,
    "rt_sigqueueinfo": 138,
    "rt_sigreturn": 139,
    "setpriority": 140,
    "getpriority": 141,
    "reboot": 142,
    "setregid": 143,
    "setgid": 144,
    "setreuid": 145,
    "setuid": 146,
    "setresuid": 147,
    "getresuid": 148,
    "setresgid": 149,
    "getresgid": 150,
    "setfsuid": 151,
    "setfsgid": 152,
    "times": 153,
    "setpgid": 154,
    "getpgid": 155,
    "getsid": 156,
    "setsid": 157,
    "getgroups": 158,
    "setgroups": 159,
    "uname": 160,
    "sethostname": 161,
    "setdomainname": 162,
    "getrlimit": 163,
    "setrlimit": 164,
    "getrusage": 165,
    "umask": 166,
    "prctl": 167,
    "getcpu": 168,
    "gettimeofday": 169,
    "settimeofday": 170,
    "adjtimex": 171,
    "getpid": 172,
    "getppid": 173,
    "getuid": 174,
    "geteuid": 175,
    "getgid": 176,
    "getegid": 177,
    "gettid": 178,
    "sysinfo": 179,
    "mq_open": 180,
    "mq_unlink": 181,
    "mq_timedsend": 182,
    "mq_timedreceive": 183,
    "mq_notify": 184,
    "mq_getsetattr": 185,
    "msgget": 186,
    "msgctl": 187,
    "msgrcv": 188,
    "msgsnd": 189,
    "semget": 190,
    "semctl": 191,
    "semtimedop": 192,
    "semop": 193,
    "shmget": 194,
    "shmctl": 195,
    "shmat": 196,
    "shmdt": 197,
    "socket": 198,
    "socketpair": 199,
    "bind": 200,
    "listen": 201,
    "accept": 202,
    "connect": 203,
    "getsockname": 204,
    "getpeername": 205,
    "sendto": 206,
    "recvfrom": 207,
    "setsockopt": 208,
    "getsockopt": 209,
    "shutdown": 210,
    "sendmsg": 211,
    "recvmsg": 212,
    "readahead": 213,
    "brk": 214,
    "munmap": 215,
    "mremap": 216,
    "add_key": 217,
    "request_key": 218,
    "keyctl": 219,
    "clone": 220,
    "execve": 221,
    "mmap": 222,
    "fadvise64": 223,
    "swapon": 224,
    "swapoff": 225,
    "mprotect": 226,
    "msync": 227,
    "mlock": 228,
    "munlock": 229,
    "mlockall": 230,
    "munlockall": 231,
    "mincore": 232,
    "madvise": 233,
    "rt_tgsigqueueinfo": 240,
    "perf_event_open": 241,
    "accept4": 242,
    "recvmmsg": 243,
    "wait4": 260,
    "prlimit64": 261,
    "fanotify_init": 262,
    "fanotify_mark": 263,
    "name_to_handle_at": 264,
    "open_by_handle_at": 265,
    "clock_adjtime": 266,
    "syncfs": 267,
    "setns": 268,
    "sendmmsg": 269,
    "process_vm_readv": 270,
    "process_vm_writev": 271,
    "kcmp": 272,
    "finit_module": 273,
    "sched_getattr": 275,
    "renameat2": 276,
    "seccomp": 277,
    "getrandom": 278,
    "memfd_create": 279,
    "bpf": 280,
    "execveat": 281,
    "userfaultfd": 282,
    "membarrier": 283,
    "mlock2": 284,
    "copy_file_range": 285,
    "preadv2": 286,
    "pwritev2": 287,
    "statx": 291,
    "rseq": 293,
    "kexec_file_load": 294,
    "pidfd_send_signal": 424,
    "io_uring_setup": 425,
    "io_uring_enter": 426,
    "io_uring_register": 427,
    "open_tree": 428,
    "move_mount": 429,
    "fsopen": 430,
    "fsconfig": 431,
    "fsmount": 432,
    "fspick": 433,
    "pidfd_open": 434,
    "clone3": 435,
    "close_range": 436,
    "openat2": 437,
    "pidfd_getfd": 438,
    "faccessat2": 439,
    "process_madvise": 440,
    "epoll_pwait2": 441,
    "mount_setattr": 442,
    "quotactl_fd": 443,
    "landlock_create_ruleset": 444,
    "landlock_add_rule": 445,
    "landlock_restrict_self": 446,
    "memfd_secret": 447,
    "process_mrelease": 448,
    "futex_waitv": 449,
    "fchmodat2": 452,
    "futex_wake": 454,
    "futex_wait": 455,
    "futex_requeue": 456,
    "open_tree_attr": 467,
}

ALLOWED = frozenset(
    """
    accept accept4 bind brk capget chdir clock_getres clock_gettime clock_nanosleep close close_range connect copy_file_range dup
    dup3 epoll_create1 epoll_ctl epoll_pwait epoll_pwait2 eventfd2 execve execveat exit exit_group faccessat faccessat2 fadvise64
    fallocate fanotify_init fanotify_mark fchdir fchmod fchmodat fchmodat2 fchown fchownat fcntl fdatasync fgetxattr flistxattr
    flock fremovexattr fsetxattr fstat fstatfs fsync ftruncate futex futex_requeue futex_wait futex_waitv futex_wake getcpu getcwd
    getdents64 getegid geteuid getgid getgroups getitimer getpeername getpgid getpid getppid getpriority getrandom getresgid
    getresuid getrlimit getrusage getsid getsockname getsockopt gettid gettimeofday getuid getxattr inotify_add_watch
    inotify_init1 inotify_rm_watch ioctl ioprio_get kill landlock_add_rule landlock_create_ruleset
    landlock_restrict_self lgetxattr linkat listen listxattr llistxattr lremovexattr lseek lsetxattr madvise membarrier
    memfd_create mincore mkdirat mknodat mlock mlock2 mlockall mmap mprotect mq_getsetattr mq_notify mq_open mq_timedreceive
    mq_timedsend mq_unlink mremap msgctl msgget msgrcv msgsnd msync munlock munlockall munmap nanosleep newfstatat openat openat2
    personality pidfd_open pidfd_send_signal pipe2 ppoll prctl pread64 preadv preadv2 process_vm_readv process_vm_writev
    pselect6 pwrite64 pwritev pwritev2 read readahead readlinkat readv recvfrom recvmmsg recvmsg removexattr renameat renameat2
    restart_syscall rseq rt_sigaction rt_sigpending rt_sigprocmask rt_sigqueueinfo rt_sigreturn rt_sigsuspend rt_sigtimedwait
    rt_tgsigqueueinfo sched_get_priority_max sched_get_priority_min sched_getaffinity sched_getattr sched_getparam
    sched_getscheduler sched_rr_get_interval sched_yield seccomp semctl semget semop
    semtimedop sendfile sendmmsg sendmsg sendto set_robust_list set_tid_address setfsgid setfsuid setgid setgroups setitimer
    setpgid setregid setresgid setresuid setreuid setrlimit setsid setsockopt setuid setxattr shmat shmctl shmdt
    shmget shutdown sigaltstack signalfd4 splice statfs statx symlinkat sync sync_file_range syncfs sysinfo tee tgkill
    timer_create timer_delete timer_getoverrun timer_gettime timer_settime timerfd_create timerfd_gettime timerfd_settime times
    tkill truncate umask uname unlinkat utimensat wait4 waitid write writev
    """.split()
)

DENIED = frozenset(
    """
    acct add_key adjtimex bpf chroot clock_adjtime clock_settime delete_module finit_module fsconfig fsmount fsopen fspick
    init_module io_uring_enter io_uring_register io_uring_setup kcmp kexec_file_load kexec_load keyctl lookup_dcookie memfd_secret
    mount mount_setattr move_mount name_to_handle_at nfsservctl open_by_handle_at open_tree open_tree_attr perf_event_open
    pidfd_getfd pivot_root process_madvise process_mrelease ptrace quotactl quotactl_fd reboot request_key
    setdomainname sethostname setns settimeofday swapoff swapon syslog umount2 unshare userfaultfd vhangup
    """.split()
)


def actions() -> dict[int, str]:
    """call number -> action; a number not here answers ENOSYS"""
    out = {NR[n]: ALLOW for n in ALLOWED}
    out.update({NR[n]: PERM for n in DENIED})
    out[NR["clone"]] = CLONE
    out[NR["socket"]] = SOCKET
    out[NR["socketpair"]] = SOCKETPAIR
    out.update({NR[n]: ITSELF for n in ITSELF_CALLS})
    out[NR["setpriority"]] = PRIORITY
    out[NR["ioprio_set"]] = IOPRIO
    return out


def _ins(code: int, jt: int, jf: int, k: int) -> bytes:
    return struct.pack("=HBBI", code, jt, jf, k & 0xFFFFFFFF)


def _ret(action: str) -> list[bytes]:
    if action == ALLOW:
        return [_ins(RET_K, 0, 0, RET_ALLOW)]
    if action == PERM:
        return [_ins(RET_K, 0, 0, RET_ERRNO | EPERM)]
    if action == NOSYS:
        return [_ins(RET_K, 0, 0, RET_ERRNO | ENOSYS)]
    if (
        action == CLONE
    ):  # the flags are the low word of argument 0: any namespace flag refuses
        return [
            _ins(LD_W_ABS, 0, 0, OFF_ARG0_LO),
            _ins(JSET_K, 0, 1, CLONE_NEW_ANY),
            _ins(RET_K, 0, 0, RET_ERRNO | EPERM),
            _ins(RET_K, 0, 0, RET_ALLOW),
        ]
    if action == ITSELF:
        return [
            _ins(LD_W_ABS, 0, 0, OFF_ARG0_LO),
            _ins(JEQ_K, 1, 0, 0),
            _ins(RET_K, 0, 0, RET_ERRNO | EPERM),
            _ins(RET_K, 0, 0, RET_ALLOW),
        ]
    if action in KINDS:
        process, group = KINDS[action]
        return [
            _ins(LD_W_ABS, 0, 0, OFF_ARG0_LO),
            _ins(JEQ_K, 1, 0, process),
            _ins(JEQ_K, 0, 2, group),
            _ins(LD_W_ABS, 0, 0, OFF_ARG1_LO),
            _ins(JEQ_K, 1, 0, 0),
            _ins(RET_K, 0, 0, RET_ERRNO | EPERM),
            _ins(RET_K, 0, 0, RET_ALLOW),
        ]
    if action == SOCKETPAIR:  # the family is the low word of argument 0
        fams = [_ins(LD_W_ABS, 0, 0, OFF_ARG0_LO)]
        for i, fam in enumerate(
            SOCKETPAIR_FAMILIES
        ):  # equal: jump to the allow at the end
            fams.append(_ins(JEQ_K, len(SOCKETPAIR_FAMILIES) - i, 0, fam))
        return fams + [
            _ins(RET_K, 0, 0, RET_ERRNO | EAFNOSUPPORT),
            _ins(RET_K, 0, 0, RET_ALLOW),
        ]
    if action == SOCKET:
        # inet first: the kernel turns socket(AF_INET, SOCK_PACKET) into AF_PACKET before it creates it, so inet's type (the low
        # four bits of argument 1, under SOCK_NONBLOCK and SOCK_CLOEXEC) is checked in its own block after the two returns, and
        # netlink's protocol (argument 2) in the block after that
        others = [f for f in SOCKET_FAMILIES if f not in (AF_INET, AF_NETLINK)]
        out = [
            _ins(LD_W_ABS, 0, 0, OFF_ARG0_LO),
            _ins(JEQ_K, len(others) + 3, 0, AF_INET),
            _ins(JEQ_K, len(others) + 7, 0, AF_NETLINK),
        ]
        for i, fam in enumerate(others):  # equal: jump to the allow after the refusal
            out.append(_ins(JEQ_K, len(others) - i, 0, fam))
        return out + [
            _ins(RET_K, 0, 0, RET_ERRNO | EAFNOSUPPORT),
            _ins(RET_K, 0, 0, RET_ALLOW),
            _ins(LD_W_ABS, 0, 0, OFF_ARG1_LO),
            _ins(ALU_AND_K, 0, 0, SOCK_TYPE_MASK),
            _ins(JEQ_K, 1, 0, SOCK_PACKET),
            _ins(RET_K, 0, 0, RET_ALLOW),
            _ins(RET_K, 0, 0, RET_ERRNO | EAFNOSUPPORT),
            _ins(LD_W_ABS, 0, 0, OFF_ARG2_LO),
            _ins(JEQ_K, 1, 0, NETLINK_ROUTE),
            _ins(RET_K, 0, 0, RET_ERRNO | EPROTONOSUPPORT),
            _ins(RET_K, 0, 0, RET_ALLOW),
        ]
    raise ValueError(action)


def runs(table: dict[int, str]) -> list[tuple[int, str]]:
    """the number line [0, 2^32) as (first number, action) runs"""
    out: list[tuple[int, str]] = []
    for nr in range(max(table, default=-1) + 2):
        action = table.get(nr, NOSYS)
        if not out or out[-1][1] != action:
            out.append((nr, action))
    return out


def _search(spans: list[tuple[int, str]]) -> list[bytes]:
    """the accumulator holds the call number; every path returns"""
    if len(spans) == 1:
        return _ret(spans[0][1])
    mid = len(spans) // 2
    low, high = _search(spans[:mid]), _search(spans[mid:])
    # nr >= the high half's first number: skip the jump over the low half
    return [_ins(JGE_K, 0, 1, spans[mid][0]), _ins(JA, 0, 0, len(low))] + low + high


def program(table: dict[int, str] | None = None) -> bytes:
    body = [
        _ins(LD_W_ABS, 0, 0, OFF_ARCH),
        _ins(JEQ_K, 1, 0, AUDIT_ARCH_AARCH64),
        _ins(RET_K, 0, 0, RET_KILL_PROCESS),
        _ins(LD_W_ABS, 0, 0, OFF_NR),
    ]
    return b"".join(body + _search(runs(actions() if table is None else table)))


class _Fprog(ctypes.Structure):
    _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.c_void_p)]


def install(libc: ctypes.CDLL) -> None:
    """Installs the device filter on every thread of the calling process (no_new_privs must already be set). Raises OSError."""
    if platform.machine() != "aarch64":
        # the program kills any other architecture's first call: refuse here, where the caller still reports it
        raise OSError(
            errno.ENOSYS, f"seccomp filter is arm64's, not {platform.machine()}'s"
        )
    code = program()
    buf = ctypes.create_string_buffer(code, len(code))
    prog = _Fprog(len(code) // 8, ctypes.addressof(buf))
    libc.syscall.restype = ctypes.c_long
    rc = libc.syscall(
        NR_SECCOMP,
        SECCOMP_SET_MODE_FILTER,
        SECCOMP_FILTER_FLAG_TSYNC,
        ctypes.byref(prog),
    )
    if (
        rc > 0
    ):  # TSYNC: the id of a thread that could not take the filter; errno is not set
        raise OSError(
            errno.EAGAIN, f"seccomp filter refused: thread {rc} could not take it"
        )
    if rc != 0:
        raise OSError(ctypes.get_errno(), "seccomp filter refused")
