#!/usr/bin/env python3
"""Run the Darling regression Mach-O fixtures with the just-built native core.

  run_guest_probes.py CORE_RECEIPT RUNTIME_ROOT EVIDENCE NATIVE_BUILD [--apple-cache DIR] [--only NAME...]

NATIVE_BUILD is the native-build folder the probes compile with: arm-hello's hello.lock.json names the clang, ld and SDK
under it. The probes in NETWORKS get a network of their own, so this account must be able to make one (a user namespace with a
network namespace in it): where Ubuntu forbids that, `sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0` for the
time of the run. They need iproute2."""

import argparse
import contextlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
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
    "network_route",
    "network_route_as_before",
    "network_route_behind_bridges",
    "network_route_ninth_card",
    "file_birth",
    "file_times",
    "timer_now",
    "kqueue_close_unwatched",
    "path_changes",
    "workloop_helper_turns",
    "cleared_after_copy",
)
# a probe run again from another probe's source, with darlingserver and the guest given these environment variables
VARIANTS = {"guest_user_ids_root": ("guest_user_ids", {"DARLINGSERVER_GUEST_ROOT": "1"}, {"GUEST_IDS_EXPECT": "root"}),
            "network_route_as_before": ("network_route", {}, {"DARLING_NETPATH": "0"})}
# probes whose guest gets a network of its own: the cards in the order in which they are made, which is the order Linux lists them
# in, each with an address. The last one is the way out, which a program knows as en0.
NETWORKS = {"network_route_behind_bridges": [("docker0", "bridge"), ("br-0123456789ab", "bridge"), ("br-1123456789ab", "bridge"),
                                             ("br-2123456789ab", "bridge"), ("eth0", "dummy")],
            "network_route_ninth_card": [*((f"card{n}", "dummy") for n in range(1, 9)), ("eth1", "dummy")]}
VARIANTS |= {name: ("network_route", {}, {"NETWORK_CARDS": " ".join([*(card for card, _ in cards[:-1]), "en0"])}) for name, cards in NETWORKS.items()}
# probes that rest past the pumps' and dispatchers' own retirement times, or wait for Linux to repeat a first packet, need longer
# than the 45 s default
SLOW = {"workloop_pump_wait": 120, "workloop_fd_reuse": 120, "kqchan_client_death": 120, "connect_in_progress": 120, "fork_kqueue": 120, "kqueue_close_unwatched": 120, "path_changes": 120, "workloop_helper_turns": 120}
ROW_LIMIT = 40
# probes after which darlingserver must be back to (within one of) its descriptor count from before the guest started:
# every process the probe made has ended and been released (D365: a thread parked in its own thread_terminate)
SERVER_FDS_BACK = {"thread_terminate_self"}
# probes whose stderr must show that the case under test happened (not only a clean exit)
EXPECT_STDERR = {"rpc_slot_reuse": "darling: lab3-0228 thread ended inside a receive",
                 "mach_msg2_large_receive": "darling: mach-msg2-refused options=0x100000001"}
# probes whose darlingserver stderr (server.log) must show that the server took the path under test
EXPECT_SERVER_LOG = {"intrstack": "darlingserver: d371-handler-stack-kept",
                     "cleared_after_copy": "darlingserver: zerocopy-ool on"}
# probes whose darlingserver answers large copies with its own sealed files (D99), as on every phone
SEALED_COPIES = {"cleared_after_copy"}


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


def own_network(name):
    """The start of a command line that runs the rest of it in this probe's network, without the rights that making it needs."""
    tools = [shutil.which(tool, path="/usr/sbin:/usr/bin:/sbin:/bin") for tool in ("unshare", "setpriv", "ip")]
    if None in tools:
        raise RuntimeError(f"{name} needs unshare and setpriv (util-linux) and ip (iproute2)")
    unshare, setpriv, ip = tools
    cards = NETWORKS[name]
    lines = ["set -e", f"{ip} link set lo up"]
    for n, (card, kind) in enumerate(cards, 1):
        lines += [f"{ip} link add {card} type {kind}", f"{ip} addr add 10.{n}.0.2/24 dev {card}", f"{ip} link set {card} up"]
    lines += [f"{ip} route add default via 10.{len(cards)}.0.1 dev {cards[-1][0]}",
              f'exec {setpriv} --ambient-caps=-all --inh-caps=-all "$@"']
    command = [unshare, "--map-current-user", "--net", "--keep-caps", "/bin/sh", "-c", "\n".join(lines), "sh"]
    tried = subprocess.run([*command, "/bin/true"], stdin=subprocess.DEVNULL, capture_output=True, text=True)
    if tried.returncode:
        raise RuntimeError(f"{name} needs a network of its own and could not make it ({tried.stderr.strip()[-300:]}); see the top of {__file__}")
    return command


def run_in_own_network(name, args):
    """This program again for one probe, whole in the probe's network: a guest in another user namespace than darlingserver hears
    nothing from it."""
    given = [args.core_receipt, args.runtime_root, args.evidence, args.native_build, *(["--apple-cache", args.apple_cache] if args.apple_cache else [])]
    if subprocess.run([*own_network(name), sys.executable, "-B", __file__, *map(str, given), "--only", name, "--in-own-network"]).returncode:
        raise RuntimeError(f"{name} failed in its own network, see above")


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
    if name in SEALED_COPIES:
        asked = Path(prefix) / "private/var/run/frostline-dserver-zerocopy"
        asked.parent.mkdir(parents=True, exist_ok=True)
        asked.write_text("1\n")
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
    parser.add_argument("--in-own-network", action="store_true", help=argparse.SUPPRESS)   # run_in_own_network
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
                    if name in NETWORKS and not args.in_own_network:
                        run_in_own_network(name, args)
                    else:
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
    if not args.in_own_network:
        print(f"Darling guest probes PASS scripts={len(probes)}")


if __name__ == "__main__":
    main()
