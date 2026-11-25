"""Exercise the installed relaunch sweep in real sibling device Landlock domains."""

import contextlib
import errno
import io
import os
import runpy
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Callable, Generator
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve()
REPO = SCRIPT.parents[4]
NSGUARD = REPO / "canon/stack/tools/frostline_nsguard.py"
RUNNER = REPO / "runtime/demoapp-launch/run.py"
WAIT = 'import sys; print("ready", flush=True); sys.stdin.read()'
ORPHAN = """\
import os, sys
if os.fork():
    os._exit(0)
os.execve(sys.argv[1], ['darling-daemon', '-I', '-B', '-c', sys.argv[2]], os.environ)
"""


def enter_domain(abi: str) -> None:
    ns = runpy.run_path(str(NSGUARD))
    lc = ns["libc"]()
    ns["check_errno"](lc.prctl(ns["PR_SET_NO_NEW_PRIVS"], 1, 0, 0, 0), "no_new_privs")
    ns["isolate"](lc, int(abi))


def target_args(mldr: str, prefix: str, match: str) -> list[str]:
    argv0 = mldr if match == "argv" else "darling-daemon"
    return [argv0, "-I", "-B", "-c", WAIT, *([prefix] if match == "argv" else [])]


@contextlib.contextmanager
def target(
    mldr: str, prefix: str, match: str, abi: str = ""
) -> Generator[int, None, None]:
    env = dict(os.environ, __mldr_vchroot=prefix)
    args = (
        [sys.executable, "-I", "-B", str(SCRIPT), "target", abi, mldr, prefix, match]
        if abi
        else target_args(mldr, prefix, match)
    )
    with subprocess.Popen(
        args,
        executable=args[0] if abi else mldr,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    ) as child:
        assert child.stdin is not None and child.stdout is not None
        try:
            ready, _, _ = select.select([child.stdout], [], [], 5)
            assert ready and child.stdout.readline() == b"ready\n"
            yield child.pid
        finally:
            child.stdin.close()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=5)


def parent_pid(pid: int) -> int:
    fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    return int(fields[1])


def end_target(pid: int, fd: int) -> None:
    signal.pidfd_send_signal(fd, signal.SIGKILL)
    assert select.select([fd], [], [], 5)[0], f"test child {pid} did not exit"


@contextlib.contextmanager
def reparented_target(mldr: str, prefix: str) -> Generator[int, None, None]:
    ns = runpy.run_path(str(NSGUARD))
    ns["check_errno"](ns["libc"]().prctl(36, 1, 0, 0, 0), "subreaper")
    with subprocess.Popen(
        [
            sys.executable,
            "-I",
            "-B",
            "-c",
            ORPHAN,
            mldr,
            "import os, sys; print(os.getpid(), flush=True); sys.stdin.read()",
        ],
        env=dict(os.environ, __mldr_vchroot=prefix),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    ) as launcher:
        assert launcher.stdin is not None and launcher.stdout is not None
        assert select.select([launcher.stdout], [], [], 5)[0]
        pid = int(launcher.stdout.readline())
        with contextlib.ExitStack() as cleanup:
            fd = os.pidfd_open(pid)
            cleanup.callback(os.close, fd)
            try:
                assert launcher.wait(timeout=5) == 0
                assert parent_pid(pid) == os.getpid() and launcher.pid != pid
                yield pid
            finally:
                launcher.stdin.close()
                if not select.select([fd], [], [], 5)[0]:
                    signal.pidfd_send_signal(fd, signal.SIGKILL)
                os.waitpid(pid, 0)


def inspect(
    mldr: str, prefix: str, sibling: int, migrated: int, unit_members: list[int]
) -> None:
    runner = runpy.run_path(str(RUNNER))
    relaunch = runner["relaunch_sweep"]
    sweep_unit = runner["relaunch_unit_sweep"]
    unit_procs = runner["TimePage"].unit_procs
    source_root = RUNNER.parents[1]
    start_ticks = runner["pid_identity"](source_root).start_ticks
    matches = runner["relaunch_mldr_matcher"](prefix, True)
    foreign = Path("/proc") / str(sibling)
    assert os.fsencode(prefix) in (foreign / "cmdline").read_bytes().split(b"\0")
    for read in (
        lambda: (foreign / "exe").readlink(),
        lambda: (foreign / "environ").read_bytes(),
    ):
        try:
            read()
        except PermissionError:
            continue
        raise AssertionError("the sibling must have opaque exe and environ")

    env_pid, argv_pid = unit_members
    assert os.readlink(f"/proc/{env_pid}/exe") == mldr
    assert b"__mldr_vchroot=" + os.fsencode(prefix) in Path(
        f"/proc/{env_pid}/environ"
    ).read_bytes().split(b"\0")
    assert parent_pid(env_pid) == os.getppid()
    assert matches(env_pid) and matches(argv_pid)
    assert not runner["relaunch_mldr_matcher"](prefix, False)(env_pid)
    # Use the unit parser on a fixture cgroup. Match and signal real processes under the installed Landlock ruleset.
    cgroup = Path(mldr).parent / "cgroup"
    group = "/ios-linux-app-proc-audit.service"
    cgroup.write_text(f"0::{group}\n")
    member_dir = Path(str(cgroup.parent) + group)
    member_dir.mkdir(exist_ok=True)
    procs = member_dir / "cgroup.procs"
    own = f"{env_pid}\n{argv_pid}\n{os.getpid()}\n"
    procs.write_text(own)

    def scan(
        match: Callable[[int], bool],
        keep: set[int],
        ticks: Callable[[int], int | None] = start_ticks,
    ) -> tuple[list[int], list[int]]:
        return sweep_unit(procs, match, keep, ticks, {})

    with mock.patch.object(
        runner["TimePage"],
        "unit_procs",
        side_effect=lambda: unit_procs(str(cgroup), str(cgroup.parent)),
    ):

        def move_after_match(pid: int) -> bool:
            assert pid == argv_pid and matches(pid)
            procs.write_text(f"{env_pid}\n{os.getpid()}\n")
            return True

        with mock.patch.object(signal, "pidfd_send_signal") as sent:
            assert scan(move_after_match, {env_pid}) == ([], [])
            sent.assert_not_called()

        procs.write_text(own)
        open_pidfd = os.pidfd_open

        def move_before_match(pid: int) -> int:
            assert pid == argv_pid
            procs.write_text(f"{env_pid}\n{os.getpid()}\n")
            return open_pidfd(pid)

        with mock.patch.object(os, "pidfd_open", side_effect=move_before_match):
            read = mock.Mock()
            assert scan(read, {env_pid}) == ([], [])
            read.assert_not_called()

        with target(mldr, prefix, "env") as own_child:
            procs.write_text(f"{own_child}\n{os.getpid()}\n")

            def exit_before_match(pid: int) -> int:
                assert pid == own_child
                fd = open_pidfd(pid)
                end_target(pid, fd)
                return fd

            with mock.patch.object(os, "pidfd_open", side_effect=exit_before_match):
                read = mock.Mock()
                assert scan(read, set()) == ([], [])
                read.assert_not_called()

        with target(mldr, prefix, "env") as own_child:
            procs.write_text(f"{own_child}\n{os.getpid()}\n")

            def exit_after_match(pid: int) -> bool:
                assert pid == own_child and matches(pid)
                fd = os.pidfd_open(pid)
                try:
                    os.kill(pid, signal.SIGKILL)
                    assert select.select([fd], [], [], 5)[0]
                finally:
                    os.close(fd)
                return True

            with mock.patch.object(signal, "pidfd_send_signal") as sent:
                assert scan(exit_after_match, set()) == ([], [])
                sent.assert_not_called()

        procs.write_text(own)
        identity = start_ticks(argv_pid)
        assert identity is not None
        read = mock.Mock()
        assert scan(read, {env_pid}, mock.Mock(return_value=None)) == ([], [])
        read.assert_not_called()
        changed_identity = mock.Mock(side_effect=[identity, identity + 1])
        with mock.patch.object(signal, "pidfd_send_signal") as sent:
            assert scan(matches, {env_pid}, changed_identity) == ([], [])
            sent.assert_not_called()

        # Model a same-UID migration into the candidate list. Membership alone does not select the sibling.
        procs.write_text(own + f"{migrated}\n")
        with mock.patch.object(signal, "pidfd_send_signal") as sent:
            assert scan(matches, {env_pid, argv_pid}) == ([], [])
            sent.assert_not_called()

        # A signal request can complete while its target is still alive.
        procs.write_text(own)
        with (
            mock.patch.object(signal, "pidfd_send_signal") as sent,
            mock.patch.object(runner["time"], "sleep"),
        ):
            assert scan(matches, {env_pid}) == ([argv_pid], [argv_pid])
            sent.assert_called_once()
        assert matches(argv_pid)

        for contents in (None, "corrupt\n", f"{argv_pid}\n", f"{os.getpid()}\n-1\n"):
            if contents is None:
                procs.unlink()
            else:
                procs.write_text(contents)
            warning = io.StringIO()
            with (
                contextlib.redirect_stderr(warning),
                target(mldr, prefix, "env") as child,
            ):
                read = mock.Mock()
                generation = {}
                assert sweep_unit(procs, read, set(), start_ticks, generation) == (
                    [],
                    [],
                )
                read.assert_not_called()
                with mock.patch.object(
                    os, "listdir", side_effect=AssertionError("host-wide scan")
                ):
                    assert relaunch(prefix, True, None, source_root, generation) == (
                        [],
                        [],
                    )
                assert Path(f"/proc/{child}/cmdline").read_bytes()
            assert generation == {
                "census_unavailable": {
                    "path": str(procs),
                    "errno": errno.ENOENT if contents is None else errno.EINVAL,
                }
            }
            assert (
                "cannot read the launch cgroup" in warning.getvalue()
                and str(procs) in warning.getvalue()
            )

        cgroup.write_text("0::/session.scope\n")
        with mock.patch.dict(os.environ):
            del os.environ["FROSTLINE_HOME"]
            os.environ["FROSTLINE_NSGUARD"] = "1"
            warning = io.StringIO()
            generation = {}
            with (
                contextlib.redirect_stderr(warning),
                mock.patch.object(
                    os, "listdir", side_effect=AssertionError("host-wide scan")
                ),
            ):
                assert relaunch(prefix, True, None, source_root, generation) == ([], [])
            assert generation == {
                "census_unavailable": {
                    "path": "/proc/self/cgroup",
                    "errno": errno.ENOENT,
                }
            }
            assert "/proc/self/cgroup" in warning.getvalue()

    with (
        mock.patch.object(
            runner["TimePage"],
            "unit_procs",
            side_effect=PermissionError(errno.EACCES, "denied"),
        ),
        contextlib.redirect_stderr(io.StringIO()),
        mock.patch.object(os, "listdir", side_effect=AssertionError("host-wide scan")),
    ):
        generation = {}
        assert relaunch(prefix, True, None, source_root, generation) == ([], [])
        assert generation == {
            "census_unavailable": {
                "path": "/proc/self/cgroup",
                "errno": errno.EACCES,
            }
        }

    cgroup.write_text(f"0::{group}\n")
    with (
        mock.patch.object(
            runner["TimePage"],
            "unit_procs",
            side_effect=lambda: unit_procs(str(cgroup), str(cgroup.parent)),
        ),
        mock.patch.dict(os.environ),
    ):
        os.environ.pop("FROSTLINE_HOME", None)
        os.environ.pop("FROSTLINE_NSGUARD", None)
        procs.write_text(own)
        with mock.patch.object(
            os, "kill", side_effect=AssertionError("numeric PID signal")
        ):
            assert relaunch(prefix, True, argv_pid, source_root, {}) == (
                [env_pid],
                [],
            )
        for pid in (argv_pid, sibling):
            assert Path(f"/proc/{pid}/cmdline").read_bytes()
        assert not Path(f"/proc/{env_pid}/cmdline").read_bytes()


def tree(abi: str, mldr: str, prefix: str, sibling: str, migrated: str) -> None:
    enter_domain(abi)
    with (
        reparented_target(mldr, prefix) as env_pid,
        target(mldr, prefix, "argv") as argv_pid,
    ):
        subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                str(SCRIPT),
                "inspect",
                mldr,
                prefix,
                sibling,
                migrated,
                str(env_pid),
                str(argv_pid),
            ],
            check=True,
            timeout=20,
            env=dict(
                os.environ,
                FROSTLINE_HOME=str(REPO),
                FROSTLINE_RELAUNCH_SWEEP_VCHROOT="1",
            ),
        )


@unittest.skipUnless(sys.platform == "linux", "needs Linux and Landlock")
class RelaunchProcDomains(unittest.TestCase):
    def test_installed_sweep_keeps_its_unit_and_ignores_sibling(self) -> None:
        ns = runpy.run_path(str(NSGUARD))
        try:
            abi = ns["landlock_abi"](ns["libc"]())
        except ns["Refused"] as error:
            self.skipTest(str(error))
        with tempfile.TemporaryDirectory() as temp:
            mldr = str(Path(temp) / "mldr")
            shutil.copyfile(sys.executable, mldr)
            os.chmod(mldr, 0o700)
            prefix = str(Path(temp) / "private-prefix")
            other_prefix = str(Path(temp) / "sibling-prefix")
            for rule_abi in sorted({min(5, abi), abi}):
                with (
                    self.subTest(abi=rule_abi),
                    target(mldr, prefix, "argv", str(rule_abi)) as sibling,
                    target(mldr, other_prefix, "argv", str(rule_abi)) as migrated,
                ):
                    self.assertEqual(os.readlink(f"/proc/{sibling}/exe"), mldr)
                    result = subprocess.run(
                        [
                            sys.executable,
                            "-I",
                            "-B",
                            str(SCRIPT),
                            "tree",
                            str(rule_abi),
                            mldr,
                            prefix,
                            str(sibling),
                            str(migrated),
                        ],
                        capture_output=True,
                        text=True,
                        timeout=30,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    op, *arguments = sys.argv[1:]
    if op == "target":
        abi_arg, loader, root, kind = arguments
        enter_domain(abi_arg)
        os.execve(loader, target_args(loader, root, kind), os.environ)
    elif op == "tree":
        tree(*arguments)
    elif op == "inspect":
        loader, root, peer, migrant, *members = arguments
        inspect(loader, root, int(peer), int(migrant), [int(pid) for pid in members])
