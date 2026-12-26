#!/usr/bin/env python3
"""Run the Darling regression Mach-O fixtures with the just-built native core.

  run_guest_probes.py CORE_RECEIPT RUNTIME_ROOT EVIDENCE NATIVE_BUILD [--apple-cache DIR] [--only NAME...]

NATIVE_BUILD is the native-build folder the probes compile with: arm-hello's hello.lock.json names the clang, ld and SDK
under it."""

import argparse
import contextlib
import importlib.util
import json
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import time

HERE = Path(__file__).resolve().parent
HELLO = HERE.parents[2] / "runtime/arm-hello/hello.py"
PROBES = (
    "connectx_loopback",
    "msg_x_datagrams",
    "at_resolve_beneath",
    "ulock_wait2",
    "mach_msg2_aux_receive",
    "sysctl_kern_proc",
    "xnu_wrong_answers",
    "kqueue_dirwatch",
    "mach_stub_calls",
    "kqueue_closestress",
    "kqueue_deferred_delete",
    "mach_wait_suspend",
    "workloop_pump_wait",
    "workloop_fd_reuse",
    "commpage_cache_line",
    "commpage_cpu_fields",
    "vm_task_pages",
    "rpc_slot_reuse",
    "thread_terminate_self",
    "mach_msg_short_receive",
    "server_call_bounds",
    "guest_user_ids",
    "guest_user_ids_root",
    "mach_object_kinds",
    "kqchan_thread_owner",
    "kqchan_client_death",
    "task_dyld_info_fork",
    "proc_peer_lookup",
    "vchroot_frames_miss",
    "workqueue_coop_width",
    "intrstack",
    "kevent_vanish_close",
    "port_destroyed_return",
    "mach_msg2_large_receive",
    "connect_in_progress",
    "fork_kqueue",
    "open_files_limit",
    "memory_figures",
    "dispatch_serial_watch",
    "signal_watch",
)
# a probe run again from another probe's source, with darlingserver and the guest given these environment variables
VARIANTS = {"guest_user_ids_root": ("guest_user_ids", {"DARLINGSERVER_GUEST_ROOT": "1"}, {"GUEST_IDS_EXPECT": "root"})}
# probes that rest past the pumps' and dispatchers' own retirement times, or wait for Linux to repeat a first packet, need longer
# than the 45 s default
SLOW = {"workloop_pump_wait": 120, "workloop_fd_reuse": 120, "kqchan_client_death": 120, "connect_in_progress": 120, "fork_kqueue": 120}
ROW_LIMIT = 40
# probes after which darlingserver must be back to (within one of) its descriptor count from before the guest started:
# every process the probe made has ended and been released (D365: a thread parked in its own thread_terminate)
SERVER_FDS_BACK = {"thread_terminate_self"}
# probes whose stderr must show that the case under test happened (not only a clean exit)
EXPECT_STDERR = {"rpc_slot_reuse": "darling: lab3-0228 thread ended inside a receive",
                 "mach_msg2_large_receive": "darling: mach-msg2-refused options=0x100000001"}
# probes whose darlingserver stderr (server.log) must show that the server took the path under test
EXPECT_SERVER_LOG = {"intrstack": "darlingserver: d371-handler-stack-kept"}


def load_hello():
    spec = importlib.util.spec_from_file_location("darling_probe_hello", HELLO)
    hello = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hello)
    return hello


def print_rows(work, name):
    """The probe's own result rows go to the build log, on a pass too: its work directory is removed afterwards."""
    rows = [line for line in (work / "guest.log").read_text(errors="replace").splitlines()
            if line.startswith(("ROW ", "VERDICT "))]
    for line in rows[:ROW_LIMIT]:
        print(f"Darling guest probe {name}: {line}", flush=True)
    if len(rows) > ROW_LIMIT:
        for line in rows[ROW_LIMIT:]:
            if "FAIL" in line:   # the row that says why is never among the ones left out
                print(f"Darling guest probe {name}: {line}", flush=True)
        print(f"Darling guest probe {name}: {len(rows) - ROW_LIMIT} more rows in guest.log", flush=True)


def server_fds(pid):
    return len(os.listdir(f"/proc/{pid}/fd"))


def print_threads(name, who, pid):
    """Each thread's wait channel and syscall line: a guest thread in recvmsg on darlingserver's socket waits for an answer."""
    for task in sorted(Path(f"/proc/{pid}/task").glob("*"), key=lambda path: int(path.name)):
        parts = []
        for field in ("wchan", "syscall"):
            try:
                parts.append((task / field).read_text(errors="replace").strip()[:120])
            except OSError as error:
                parts.append(f"<{error.strerror}>")
        print(f"Darling guest probe {name}: {who} thread {task.name} {' | '.join(parts)}", flush=True)


@contextlib.contextmanager
def started_server(hello, work, build, prefix, environment):
    """hello.Server, started with these variables added to the environment it inherits (and only it)"""
    with contextlib.ExitStack() as stack:
        saved = {key: os.environ.get(key) for key in environment}
        os.environ.update(environment)
        try:
            server = stack.enter_context(hello.Server(str(work), build, prefix))
        finally:
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
        yield server


def run_probe(hello, native, build, runtime, work, name, extra_environment):
    print(f"Darling guest probe {name}: running", flush=True)
    work.mkdir()
    source, server_environment, guest_environment = VARIANTS.get(name, (name, {}, {}))
    obj = work / f"{name}.o"
    executable = work / name
    sdk = hello.lane_path(native, "sdk")
    lane = hello.LOCK["compiler"]
    subprocess.run([
        hello.lane_path(native, "clang"), "-target", lane["target"], "-isysroot", sdk,
        "-Wno-deprecated-declarations", "-O2", "-c", str(HERE / f"{source}.c"), "-o", str(obj),
    ], check=True)
    subprocess.run([
        hello.lane_path(native, "ld"), "-arch", "arm64", "-platform_version", "ios-simulator",
        lane["deployment_target"], lane["sdk_version"], "-syslibroot", sdk,
        "-undefined", "error", "-twolevel_namespace", str(obj), "-o", str(executable), "-lSystem",
    ], check=True)
    prefix, _ = hello.make_prefix(str(work), build, str(executable))
    (Path(prefix) / "tmp").mkdir()   # the guest's /tmp, as a phone has one: a probe makes its files there
    with started_server(hello, work, build, prefix, server_environment) as server:
        pid = server.proc.pid
        pidfd = os.pidfd_open(pid)  # D314: mldr names the server by its pidfs inode
        inode = os.fstat(pidfd).st_ino
        os.close(pidfd)
        environment = hello.base_env(prefix, runtime, extra_environment | guest_environment | {
            "__mldr_ptracer": f"{pid}:{inode}",
            **hello.emulation_env(hello.EMULATION),
            # As the kit does: 26.x dyld_sim refuses the default 20.6.0 host. D277 answers 27.x itself.
            **hello.profile_env("experimental-darwin23"),
            "DARLING_PSYNCH_INPROC": "0",
            "OS_ACTIVITY_MODE": "disable",
        })
        # Reuse the arm-hello guest layout. Give each probe its own cwd and server.
        with (work / "guest.log").open("wb") as log, (work / "guest.err").open("wb") as err:
            fds_before = server_fds(server.proc.pid)
            started = time.monotonic()
            proc = subprocess.Popen(
                [*hello.limits(), build["artifacts"][hello.MLDR]["path"], str(Path(prefix) / "bin/hello")],
                env=environment, cwd=prefix, stdin=subprocess.DEVNULL, stdout=log, stderr=err,
                start_new_session=True,
            )
            try:
                status = proc.wait(timeout=SLOW.get(name, 45))
            except subprocess.TimeoutExpired:
                print_threads(name, "guest", proc.pid)
                print_threads(name, "darlingserver", server.proc.pid)
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
                print_rows(work, name)
                for line in (work / "guest.err").read_text(errors="replace").splitlines()[-ROW_LIMIT // 4:]:
                    print(f"Darling guest probe {name}: stderr {line}", flush=True)
                server_state = "still running" if server.proc.poll() is None else f"exited {server.proc.returncode}"
                raise RuntimeError(f"{name} timed out after {time.monotonic() - started:.1f} s (darlingserver {server_state}), "
                                   f"see {work / 'guest.log'}") from None
            ran = time.monotonic() - started
        print_rows(work, name)
        if status or server.proc.poll() is not None:
            raise RuntimeError(f"{name} exited {status}, see {work / 'guest.log'} and {work / 'server.log'}")
        if name in SERVER_FDS_BACK:
            fds_after = server_fds(server.proc.pid)
            deadline = time.monotonic() + 5
            while fds_after > fds_before + 1 and time.monotonic() < deadline:   # releases run on the server's own loop
                time.sleep(0.1)
                fds_after = server_fds(server.proc.pid)
            print(f"Darling guest probe {name}: server descriptors {fds_before} -> {fds_after}", flush=True)
            if fds_after > fds_before + 1:
                raise RuntimeError(f"{name}: darlingserver kept {fds_after - fds_before} descriptors after the guest's processes ended "
                                   f"({fds_before} -> {fds_after}): a process was not released")
        expected = EXPECT_STDERR.get(name)
        if expected and expected not in (work / "guest.err").read_text(errors="replace"):
            raise RuntimeError(f"{name} never printed {expected!r}: the case did not happen, see {work / 'guest.err'}")
        expected = EXPECT_SERVER_LOG.get(name)
        if expected and expected not in (work / "server.log").read_text(errors="replace"):
            raise RuntimeError(f"{name}: darlingserver never printed {expected!r}: the path under test did not run, "
                               f"see {work / 'server.log'}")
    print(f"Darling guest probe {name}: PASS {ran:.1f} s", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("core_receipt", type=Path)
    parser.add_argument("runtime_root", type=Path)
    parser.add_argument("evidence", type=Path)
    parser.add_argument("native_build", type=Path, help="the native-build folder: the compiler lane's root")
    parser.add_argument("--apple-cache", type=Path)
    parser.add_argument("--only", nargs="+", choices=PROBES, help="run just these probes (diagnosis; the build gate runs all)")
    args = parser.parse_args()
    probes = tuple(args.only) if args.only else PROBES
    hello = load_hello()
    native = str(args.native_build.resolve(strict=True))
    build = json.loads(args.core_receipt.read_text())["build"]
    runtime = {"runtime_root": str(args.runtime_root.resolve(strict=True))}
    environment = {}
    if args.apple_cache:
        environment = {
            "DYLD_SHARED_CACHE_DIR": hello.SYSTEM_ROOT + str(args.apple_cache.resolve(strict=True)),
            "DYLD_SHARED_REGION": "private",
        }

    # darlingserver needs a short socket path, independent of the build directory.
    args.evidence.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="dp-") as directory:
        work = Path(directory)
        failed = []
        try:
            for name in probes:
                try:
                    run_probe(hello, native, build, runtime, work / name, name, environment)
                except (RuntimeError, subprocess.CalledProcessError) as error:
                    print(f"Darling guest probe {name}: FAIL {error}", flush=True)
                    failed.append(name)
        finally:
            for name in probes:
                evidence = args.evidence / name
                evidence.mkdir(exist_ok=True)
                for log in (work / name).glob("guest.*"):
                    (evidence / log.name).write_bytes(log.read_bytes())
                for log in (work / name).glob("server.log"):
                    (evidence / log.name).write_bytes(log.read_bytes())
    if failed:
        raise SystemExit(f"Darling guest probes FAIL {' '.join(failed)}")
    print(f"Darling guest probes PASS scripts={len(probes)}")


if __name__ == "__main__":
    main()
