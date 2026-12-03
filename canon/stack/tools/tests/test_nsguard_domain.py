"""Device Landlock tests use only trace targets and mounts created by the test."""

import contextlib
import ctypes
import errno
import importlib.util
import json
import os
import resource
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Generator
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve()
HELPER = SCRIPT.parents[1] / "frostline_nsguard.py"
SOURCE_GUARD = HELPER.parents[3] / "runtime/arm-cpu-query"
spec = importlib.util.spec_from_file_location("frostline_test_nsguard", HELPER)
assert spec is not None and spec.loader is not None
ns = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ns)


class KernelDomain(unittest.TestCase):
    def test_native_signal_scope(self) -> None:
        self.run_probe("scope")

    def test_forced_fallback(self) -> None:
        self.run_probe("fallback")

    def run_probe(self, mode: str) -> None:
        try:
            abi = ns.landlock_abi(ns.libc())
        except ns.Refused as error:
            self.skipTest(str(error))
        if abi < 3 or (abi < 6 and mode == "scope"):
            self.skipTest("the kernel lacks the required Landlock ABI")
        command = [
            "unshare",
            "--user",
            "--map-root-user",
            "--mount",
            "--propagation",
            "private",
            "setpriv",
            "--bounding-set=-sys_resource",
        ]
        check = subprocess.run([*command, "true"], capture_output=True, timeout=5)
        if check.returncode:
            self.skipTest("unprivileged mount namespaces are unavailable")
        with tempfile.TemporaryDirectory() as tmp:
            res = subprocess.run(
                [*command, sys.executable, "-B", str(SCRIPT), mode, tmp],
                env=dict(
                    os.environ,
                    PYTHONPATH=os.pathsep.join((str(HELPER.parent), str(SOURCE_GUARD))),
                ),
                capture_output=True,
                text=True,
                timeout=20,
            )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        result = json.loads(res.stdout)
        self.assertEqual(
            result["outside"], [False, False, False, False, mode == "fallback"]
        )
        self.assertEqual(result["inside"], [True] * 5)
        self.assertFalse(result["mount"])
        self.assertEqual(result["tree_cross_directory"], [True, True])
        self.assertEqual(result["guest_cross_directory"], [True, True])
        self.assertEqual(result["nested_guest"], [True, False, False])
        # Ruling 28 tracks this remaining same-uid permission.
        self.assertTrue(result["outside_same_uid_prlimit"])


TARGET = """
import ctypes, os, sys
lc=ctypes.CDLL(None, use_errno=True)
lc.prctl(0x59616d61, ctypes.c_ulong(-1), 0, 0, 0)
b=ctypes.create_string_buffer(b'test')
print(ctypes.addressof(b), flush=True)
sys.stdin.read()
"""


@contextlib.contextmanager
def target() -> Generator[tuple[int, int], None, None]:
    with subprocess.Popen(
        [sys.executable, "-c", TARGET],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as child:
        assert child.stdout is not None and child.stdin is not None
        try:
            yield child.pid, int(child.stdout.readline())
        finally:
            child.stdin.close()
            child.wait(timeout=5)


class Iovec(ctypes.Structure):
    _fields_ = [("base", ctypes.c_void_p), ("size", ctypes.c_size_t)]


def accesses(peer: tuple[int, int]) -> list[bool]:
    pid, addr = peer
    result = []
    for part in ("root", "fd/0", "environ"):
        try:
            fd = os.open(
                f"/proc/{pid}/{part}", os.O_PATH if part != "environ" else os.O_RDONLY
            )
        except PermissionError:
            result.append(False)
        else:
            os.close(fd)
            result.append(True)
    lc = ctypes.CDLL(None, use_errno=True)
    dst = ctypes.create_string_buffer(4)
    local = Iovec(ctypes.addressof(dst), 4)
    remote = Iovec(addr, 4)
    rc = lc.process_vm_readv(pid, ctypes.byref(local), 1, ctypes.byref(remote), 1, 0)
    result.append(rc == 4 and dst.raw == b"test")
    try:
        os.kill(pid, 0)
    except PermissionError:
        result.append(False)
    else:
        result.append(True)
    return result


def cross_directory_ops(directory: Path) -> list[bool]:
    origin, dest = directory / "origin", directory / "dest"
    origin.mkdir()
    dest.mkdir()
    src = origin / "test"
    src.write_bytes(b"test")
    moved, linked = dest / "moved", origin / "linked"
    os.replace(src, moved)
    os.link(moved, linked)
    return [not src.exists(), moved.stat().st_ino == linked.stat().st_ino]


def nested_guest(
    directory: Path, outside: tuple[int, int]
) -> tuple[list[bool], list[bool]]:
    spec = importlib.util.spec_from_file_location(
        "source_guard", SOURCE_GUARD / "source_guard.py"
    )
    assert spec is not None and spec.loader is not None
    guard = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(guard)
    allowed = directory / "guest"
    allowed.mkdir()
    # Linux defines the same Landlock syscall numbers on x86_64 and ARM64.
    with mock.patch("platform.machine", return_value="aarch64"):
        guard.restrict([str(allowed)])
    (allowed / "allowed").touch()
    with contextlib.suppress(PermissionError):
        (directory / "denied").touch()
    return [
        (allowed / "allowed").is_file(),
        (directory / "denied").exists(),
        accesses(outside)[0],
    ], cross_directory_ops(allowed)


def child_probe(mode: str, directory: Path, outside: tuple[int, int]) -> None:
    lc = ns.libc()
    ns.check_errno(lc.unshare(ns.CLONE_NEWNS), "unshare tree")
    ns.isolate(lc, 5 if mode == "fallback" else ns.landlock_abi(lc))
    dest = directory / "mount"
    dest.mkdir()
    mounted = lc.mount(b"tmpfs", os.fsencode(dest), b"tmpfs", 0, b"size=4k") == 0
    if not mounted:
        assert ctypes.get_errno() in (errno.EPERM, errno.EACCES)
    if mounted:
        assert lc.umount(os.fsencode(dest)) == 0
    with target() as inside:
        pid, _ = outside
        limits = resource.prlimit(pid, resource.RLIMIT_NOFILE)
        result = {
            "inside": accesses(inside),
            "outside": accesses(outside),
            "mount": mounted,
            "tree_cross_directory": cross_directory_ops(directory),
            "outside_same_uid_prlimit": resource.prlimit(
                pid, resource.RLIMIT_NOFILE, limits
            )
            == limits,
        }
        result["nested_guest"], result["guest_cross_directory"] = nested_guest(
            directory, outside
        )
        print(json.dumps(result))


def run_probe(mode: str, directory: Path) -> None:
    with target() as outside:
        assert accesses(outside) == [True] * 5
        child_probe(mode, directory, outside)


if __name__ == "__main__":
    run_probe(sys.argv[1], Path(sys.argv[2]))
