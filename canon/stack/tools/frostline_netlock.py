"""lane net-replay r2 (root ruling C, review 1285 finding 13): loopback-only egress for one device while it replays.

Root, through the service user's existing sudo helper (no new sudoers program; frostline_nsguard's SUDO_HELPERS unchanged):

    sudo -n /usr/bin/python3 -B PREFIX/stack/tools/frostline_mount.py net-lock CGROUP

CGROUP is the device's app unit cgroup as /proc/PID/cgroup names it (/user.slice/.../app.slice/ios-linux-app-...service).
It must be an existing cgroup v2 folder, reached without links, owned by the caller (SUDO_UID): a caller can only ever lock
its own units. The helper adds, in Frostline's own table `inet frostline_netlock` (chain `out`, hook output):

    socket cgroupv2 level N "CGROUP" meta nfproto ipv4 ip daddr != 127.0.0.0/8 counter reject comment "TAG"
    socket cgroupv2 level N "CGROUP" meta nfproto ipv6 ip6 daddr != ::1 counter reject comment "TAG"

so every socket the device opens (WebSocket, WKWebView helper, background session, raw socket, Network.framework) fails
closed unless it goes to loopback, where the broker and the device's own services are. Reject only: nothing is ever opened.
TAG = fl-netlock pid=<helper pid> start=<its start time> uid=<caller>. It prints one JSON line per change:
    {"locked": true, "rules": 2}   then   {"blocked": N}  (N = packets rejected so far; a refused connect is one)
and on stdin EOF, SIGTERM/SIGHUP/SIGINT or the cgroup going away it deletes its own rules (by handle) and prints
{"locked": false, "blocked": N, "end": WHY}. Rules whose helper is dead (by pid and start time) are swept by the next lock.
Fail closed: if a rule cannot be added the helper prints {"locked": false, "error": ...} and exits 1."""

from __future__ import annotations

import json
import os
import re
import select
import signal
import stat
import subprocess
import sys
from typing import Protocol, TextIO

NFT = "/usr/sbin/nft"
TABLE = "frostline_netlock"
CHAIN = "out"
CG_ROOT = "/sys/fs/cgroup"
StrPath = str | os.PathLike[str]


class RuleBackend(Protocol):
    def ensure_table(self) -> None: ...
    def add(self, text: str) -> int: ...
    def rules(self) -> list[tuple[int, str, int]]: ...
    def delete(self, handle: int) -> None: ...


TAG_RE = re.compile(r"fl-netlock pid=(\d+) start=(\d+) uid=(\d+)")
POLL_S = 2.0


class Refused(Exception):
    pass


def check_cgroup(cgroup: str, uid: int, root: StrPath = CG_ROOT) -> tuple[str, int]:
    """(relative path, level) of a cgroup the caller owns; refused otherwise. Walked from the cgroup root with O_NOFOLLOW."""
    if (
        not isinstance(cgroup, str)
        or not cgroup.startswith("/")
        or len(cgroup) > 1024
        or not re.fullmatch(r"(/[A-Za-z0-9@_.:\\-]{1,255})+", cgroup)
        or any(p in (".", "..") for p in cgroup.split("/"))
    ):
        raise Refused(
            "cgroup must be an absolute cgroup path (letters, digits, @ _ . : \\ -)"
        )
    parts = cgroup.strip("/").split("/")
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        for p in parts:
            nfd = os.open(
                p,
                os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                dir_fd=fd,
            )
            os.close(fd)
            fd = nfd
        st = os.fstat(fd)
    except OSError as e:
        raise Refused(f"no cgroup {cgroup} ({e.strerror})") from None
    finally:
        os.close(fd)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != uid:
        raise Refused(f"cgroup {cgroup} is not yours")
    return "/".join(parts), len(parts)


def rule_texts(rel: str, level: int, tag: str) -> list[str]:
    sel = f'socket cgroupv2 level {level:d} "{rel}"'
    return [
        f'{sel} meta nfproto ipv4 ip daddr != 127.0.0.0/8 counter reject comment "{tag}"',
        f'{sel} meta nfproto ipv6 ip6 daddr != ::1 counter reject comment "{tag}"',
    ]


def start_time(pid: int, proc: StrPath = "/proc") -> int | None:
    try:
        with open(f"{proc}/{pid:d}/stat") as f:
            return int(f.read().rsplit(")", 1)[1].split()[19])
    except (OSError, ValueError, IndexError):
        return None


class Nft:
    """The nft calls, one place (tests give a fake)."""

    def __init__(self, exe: str = NFT) -> None:
        self.exe = exe

    def run(self, *args: str, check: bool = True) -> str:
        r = subprocess.run(
            [self.exe] + list(args), capture_output=True, text=True, timeout=20
        )
        if check and r.returncode:
            raise Refused(
                "nft {}: {}".format(
                    args[0] if args else "", (r.stderr or r.stdout).strip()[-300:]
                )
            )
        return r.stdout

    def ensure_table(self) -> None:
        self.run("add", "table", "inet", TABLE)
        self.run(
            "add",
            "chain",
            "inet",
            TABLE,
            CHAIN,
            "{ type filter hook output priority 0; policy accept; }",
        )

    def add(self, text: str) -> int:
        out = self.run("--echo", "--handle", "add", "rule", "inet", TABLE, CHAIN, text)
        m = re.search(r"# handle (\d+)", out)
        if not m:
            raise Refused("nft did not report the new rule handle")
        return int(m.group(1))

    def rules(self) -> list[tuple[int, str, int]]:
        """[(handle, comment, packets)] of this chain."""
        out = self.run("-j", "list", "chain", "inet", TABLE, CHAIN, check=False)
        try:
            doc = json.loads(out or "{}")
        except ValueError:
            return []
        res = []
        for item in doc.get("nftables", []):
            r = item.get("rule")
            if not r:
                continue
            pk = sum(
                e["counter"].get("packets", 0)
                for e in r.get("expr", [])
                if isinstance(e, dict) and "counter" in e
            )
            res.append((r.get("handle"), r.get("comment", ""), pk))
        return res

    def delete(self, handle: int) -> None:
        self.run(
            "delete", "rule", "inet", TABLE, CHAIN, "handle", str(handle), check=False
        )


def sweep(nft: RuleBackend, proc: StrPath = "/proc") -> int:
    """Delete rules whose helper is gone (pid dead or reused)."""
    n = 0
    for handle, comment, _ in nft.rules():
        m = TAG_RE.fullmatch(comment or "")
        if m and start_time(int(m.group(1)), proc) != int(m.group(2)):
            nft.delete(handle)
            n += 1
    return n


def emit(obj: object, out: TextIO = sys.stdout) -> None:
    out.write(json.dumps(obj, separators=(",", ":")) + "\n")
    out.flush()


def lock(
    cgroup: str,
    uid: int,
    nft: RuleBackend | None = None,
    stdin: TextIO | None = None,
    out: TextIO = sys.stdout,
    root: StrPath = CG_ROOT,
    poll_s: float = POLL_S,
    proc: StrPath = "/proc",
) -> int | None:
    """Add the rules, report, hold until told to stop, remove them. Returns the exit code."""
    nft = nft or Nft()
    stdin = stdin if stdin is not None else sys.stdin
    try:
        rel, level = check_cgroup(cgroup, uid, root)
    except Refused as e:
        emit({"locked": False, "error": str(e)}, out)
        return 2
    tag = f"fl-netlock pid={os.getpid():d} start={start_time(os.getpid(), proc)} uid={uid:d}"
    handles, why, stop = [], "stdin", []
    for s in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(s, lambda n, _f: stop.append(signal.Signals(n).name))
    try:
        nft.ensure_table()
        sweep(nft, proc)
        for text in rule_texts(rel, level, tag):
            handles.append(nft.add(text))
        emit({"locked": True, "rules": len(handles)}, out)
        last = None
        while True:
            pk = sum(p for h, c, p in nft.rules() if h in handles)
            if pk != last:
                emit({"blocked": pk}, out)
                last = pk
            if stop:
                why = stop[0]
                break
            if not os.path.isdir(os.path.join(root, rel)):
                why = "cgroup-gone"
                break
            r, _, _ = select.select([stdin], [], [], poll_s)
            if r and not stdin.readline():
                why = "stdin"
                break
        return 0
    except Refused as e:
        emit({"locked": False, "error": str(e)}, out)
        why = "error"
        return 1
    finally:
        pk = sum(p for h, c, p in nft.rules() if h in handles) if handles else 0
        for h in handles:
            nft.delete(h)
        if handles:
            emit({"locked": False, "blocked": pk, "end": why}, out)


def main(argv: list[str], uid: int) -> int | None:
    """frostline_mount.py net-lock CGROUP (root, SUDO_UID = uid)."""
    if len(argv) != 1:
        emit({"locked": False, "error": "usage: net-lock CGROUP"})
        return 2
    if not os.access(NFT, os.X_OK):
        emit({"locked": False, "error": f"nftables ({NFT}) is not installed"})
        return 1
    return lock(argv[0], uid)


if __name__ == "__main__":  # not a sudo entry point: frostline_mount.py net-lock is
    sys.exit(
        "run through: sudo -n /usr/bin/python3 -B PREFIX/stack/tools/frostline_mount.py net-lock CGROUP"
    )
