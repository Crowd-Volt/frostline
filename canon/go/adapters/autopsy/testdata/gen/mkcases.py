#!/usr/bin/env python3
"""Writes the hand-made cases of testdata/cases (see run_cases.py): one small run folder per behaviour of the autopsy engine.

    python3 -I mkcases.py CASES_DIR
"""
import gzip, json, os, shutil, sys
from pathlib import Path

OUT = Path(sys.argv[1])
T0 = 1_796_000_000.0  # a fixed clock: 2026-11-30 22:13:20 UTC


def put(root: Path, rel: str, data) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        data = data.encode()
    if len(data) > 32768:
        p = p.with_name(p.name + ".fixture.gz")
        data = gzip.compress(data, 9, mtime=0)
    p.write_bytes(data)


def case(name, files=None, *, run="run-001", via="analyze", args=None, req=None, state_files=None, mtimes=None, human=True,
         symlinks=None, hardlinks=None, subst=None, sparse=None, modes=None, analysis_seconds=1.5, mkrun=True, fill=None):
    d = OUT / name
    if d.exists():
        shutil.rmtree(d)
    state = d / "state"
    state.mkdir(parents=True)
    if mkrun:
        (state / run).mkdir(parents=True, exist_ok=True)
    for rel, data in (files or {}).items():
        put(state / run, rel, data)
    for rel, data in (state_files or {}).items():
        put(state, rel, data)
    desc = {"name": name, "run": run, "via": via, "analysis_seconds": analysis_seconds, "human": human,
            "mtimes": {(k[6:] if k.startswith("state:") else run + "/" + k): v for k, v in (mtimes or {}).items()}, "symlinks": symlinks or [], "hardlinks": hardlinks or [],
            "subst": subst or [], "modes": modes or {}}
    if fill:
        desc["fill"] = fill
    if sparse:
        desc["sparse"] = sparse
    if via == "analyze":
        desc["args"] = args or {}
    else:
        desc["req"] = req or {}
    (d / "case.json").write_text(json.dumps(desc, indent=1, sort_keys=True))


def lines(*xs):
    return "\n".join(xs) + "\n"


def filler(n, prefix="noise line "):
    return "".join("%s%d\n" % (prefix, i) for i in range(n))

# ------------------------------------------------------------------------------------------------ native faults
case("nf-syms-and-frames", {
    "session.json": json.dumps({"state": "failed", "device": "d1", "app": {"source": "/x/Hello.app/", "bundle_id": "com.e.hello", "version": "2"}}),
    "stderr.log": lines(
        "linux-display daemon-spawn tag=DisplayHost pid=900",
        "linux-display launched actual-child pid=1001",
        "darling: native-fault-addr tid=77 pid=1001 signal=11 code=2 addr=0xdeadbeef exe=Hello",
        "darling: native-fault-symbol tid=77 what=pc addr=0x104002114 image=/Applications/Hello.app/Hello offset=0x2114 path=/Applications/Hello.app/Hello",
        "darling: native-fault-symbol tid=77 what=lr addr=0x104003408 image=anon offset=0x0",
        "darling: native-fault-symbol tid=77 what=fp addr=0x16f000 image=libsystem_kernel.dylib offset=0x1234",
        "darling: native-fault tid=77 signal=11 code=2 pc=0x104002114 lr=0x104003408",
        "darling: native-fault-frame tid=77 frame=0 fp=0x16f000 lr=0x104003408",
        "darling: native-fault-frame tid=78 frame=0 fp=0x16f000 lr=0x104003999",
        "darling: native-fault-frame tid=77 frame=1 fp=0x16f100 lr=0x104003500",
    ),
    "symbols-shared-cache.json": json.dumps({"Hello": {"0x2100": "-[HelloVC crash]", "0x1000": "main"}, "libsystem_kernel.dylib": {"0x1200": "__pthread_kill"}}),
}, args={"device": "d1"}, mtimes={"stderr.log": T0, "session.json": T0})

case("nf-no-syms-maps-and-nm", {
    "stderr.log": lines(
        "darling: native-fault tid=5 signal=6 code=-6 pc=0x180034f44 lr=0x180034f00",
        "darling: native-fault-frame tid=5 frame=0 fp=0x1 lr=0x1800ABCDE",
        "darling: native-fault-frame tid=5 frame=1 fp=0x1 lr=0x105000010",
        "darling: native-fault-frame tid=5 frame=2 fp=0x1 lr=0x7ffdeadbeef",
        "linux-display real-child pid=44 waited=44 status=0006",
    ),
    "maps-app.txt": lines(
        "180000000-180100000 r-xp 00000000 00:00 0 /usr/lib/system/libxpc.dylib",
        "180100000-180200000 r--p 00100000 00:00 0 /usr/lib/system/libxpc.dylib",
        "105000000-105100000 r-xp 00000000 00:00 0 /Applications/App.app/App",
        "garbage line",
        "7f0000000000-7f0000001000 rw-p 00000000 00:00 0 [heap]",
    ),
    "symbols.nm": lines("# comment", "0x180034f44 T _xpc_connection_handle_disconnect_event.cold.1", "180034f00 t _helper", "libxpc.dylib:", "0x180000100 T _xpc_init"),
    "symbols.map": lines("App+0x10 -[App start]", "App+0x20 main", "badline", "0x1800ABCDE T _lookup_abs"),
}, mtimes={})

case("nf-pending-only", {
    "stderr.log": lines(
        "darling: native-fault-addr tid=9 pid=33 signal=7 code=1 addr=0x10",
        "darling: native-fault-symbol tid=9 what=pc addr=0x500 image=dyld offset=0x44",
        "darling: native-fault-addr tid=10 pid=34 signal=7 code=1 addr=0x20",
    )})

case("nf-daemon-exe-and-pidtag", {
    "server.log": lines(
        "linux-display daemon-spawn tag=notifyd pid=70",
        "darling: native-fault tid=71 signal=4 code=1 pc=0x10 lr=0x20",
    ),
    "stderr.log": lines("linux-display daemon-spawn tag=notifyd pid=70"),
})

case("nf-abort-with-reason-and-known-site", {
    "stderr.log": lines(
        "darling: abort-reason kind=abort pid=9 ns=7 code=0x1 flags=0x0 reason=Disconnect with invalid receive port",
        "darling: abort-reason kind=exit ns=99 code=0x2 flags=0x0 reason=",
        "darling: native-fault-symbol tid=3 what=pc addr=0x180034f44 image=libxpc.dylib offset=0x34f44",
        "darling: native-fault tid=3 signal=6 code=0 pc=0x180034f44 lr=0x180034f00 mono_us=123456",
    )})

case("abort-frostline", {
    "stderr.log": lines(
        "frostline-abort pid=5 caller=libxpc.dylib+0x34f44 frames=libsystem_c.dylib+0x1234,0x180000000,sym_raw,libxpc.dylib+0x34f44",
        "frostline-abort pid=6 caller=0x105000010",
        "linux-display launched actual-child pid=5",
    ),
    "maps.txt": "180000000-180100000 r-xp 00000000 00:00 0 /usr/lib/system/libxpc.dylib\n",
})
case("abort-frostline-plain", {"app.stderr": lines("frostline-abort pid=8 caller=main")})

# ------------------------------------------------------------------------------------------------ crash reports and traces
IPS_BODY = {
    "procName": "DemoApp", "pid": 4242, "faultingThread": 1,
    "exception": {"type": "EXC_BAD_ACCESS", "signal": "SIGSEGV", "codes": "0x0000000000000001, 0x0000000000000018"},
    "termination": {"indicator": "Segmentation fault: 11"},
    "usedImages": [{"name": "DemoApp", "base": 4294967296}, {"path": "/usr/lib/libswiftCore.dylib", "base": 6442450944}, "junk"],
    "threads": [{"id": 1, "frames": []},
                {"id": 2, "name": "main", "queue": "com.apple.main-thread", "frames": [
                    {"imageIndex": 0, "imageOffset": 8448, "symbol": "-[VC crash]"},
                    {"imageIndex": 1, "imageOffset": 100},
                    {"imageIndex": 0, "imageOffset": 4096},
                    {"imageIndex": 2, "imageOffset": 1},
                    {"imageIndex": 9, "imageOffset": 1},
                    "notaframe",
                    {"imageOffset": "x"}]}],
}
case("ips-two-object", {"crash.ips": json.dumps({"app_name": "DemoApp", "pid": 1, "exception_type": "EXC_BAD_ACCESS"}) + "\n" + json.dumps(IPS_BODY),
                        "symbols.json": json.dumps({"images": {"DemoApp": {"0x1000": "main_sym"}}})})
case("ips-single-abort", {"crash.ips": json.dumps({"procName": "backboardd", "pid": 9, "faultingThread": 0, "exception": {"type": "EXC_CRASH", "signal": "SIGABRT"},
                                                  "usedImages": [], "threads": [{"id": 5, "frames": [{"imageIndex": 0, "imageOffset": 4}]}]})})
case("ips-invalid-and-empty", {"bad.ips": "{not json", "empty.ips": "   "})
case("ips-no-signal-header-only", {"a.ips": json.dumps({"x": 1}) + json.dumps({"y": [1, 2]}), "b.ips": json.dumps([1, 2, 3])})
case("ips-nested-deep", {"deep.ips": "[" * 80 + "]" * 80})
case("ips-non-ascii", {"u.ips": json.dumps({"procName": "Dé mo", "pid": True, "faultingThread": 0, "exception": {"signal": "sigsegv", "codes": [1, 2.5, None]},
                                           "threads": [{"frames": [{"imageIndex": 0, "imageOffset": 1, "symbol": "symé"}]}],
                                           "usedImages": [{"name": "/a/b/Ünï", "base": 16}]}, ensure_ascii=False)})

case("lldb-trace", {"crash.lldb": lines(
    "(lldb) bt",
    "* thread #1, tid = 0x1a2b, name = 'main', queue = 'com.apple.main-thread', stop reason = EXC_BAD_ACCESS (code=1, address=0x18)",
    "  * frame #0: 0x0000000104002114 DemoApp`-[VC crash] + 20 at VC.m:10",
    "    frame #1: 0x0000000104003408 DemoApp`main + 40",
    "    frame #2: 0x0000000180000000 libdyld.dylib`start",
    "* thread #2, stop reason = signal SIGABRT",
    "    frame #0: 0x1 libsystem_kernel.dylib`__pthread_kill + 8",
    "* thread #3, name = 'x', stop reason = EXC_BREAKPOINT (code=1)",
    "* thread #4",
)})
case("lldb-frame-first", {"app.stderr": lines("    frame #0: 0x0000000104002114 DemoApp`doit + 4", "    frame #1: 0x0000000104002118 DemoApp`main")})
case("gdb-trace", {"crash.gdb": lines(
    "Program received signal SIGABRT, Aborted.",
    "#0  0x00007ffff7a42387 in raise () from /lib64/libc.so.6",
    "#1  0x00007ffff7a43a78 in abort () from /lib64/libc.so.6",
    "#2  0x000000000040052d in main (argc=1) at t.c:5",
    "#3  foo ()",
), "stderr.log": "Program received signal SIGSEGV, Segmentation fault.\n"})
case("gdb-frames-no-header", {"x.stacks": lines("#0  0x1 in a () from /lib/liba.so", "#1  b () at b.c:2")})
case("crash-text-report", {"app.crash": lines(
    "Process:               DemoApp [1234]",
    "Exception Type:        EXC_CRASH (SIGABRT)",
    "Crashed Thread:        3",
    "0   libsystem_kernel.dylib           0x0000000180bd7c0c __pthread_kill + 8",
    "1   DemoApp                          0x0000000104002114 -[VC crash] + 20",
    "Exception Type:        EXC_BAD_ACCESS",
)})
case("crash-text-report-segv", {"app.crash": lines("Process: Foo Bar [9]", "Exception Type: EXC_BAD_ACCESS (SIGSEGV)", "Crashed Thread: 0",
                                                   "0 Foo 0x1 main + 1")})

# ------------------------------------------------------------------------------------------------ signals, daemons, exits
case("sigtrace-watchdog", {"sigtrace.txt": lines(
    "SIG9 t=12.5 sender_pid=1 sender_tid=1 sender_comm=watchdog foo=bar target_pid=77 target_comm=DisplayHost code=-2",
    "ustack:", "  frame_a", "kstack:", "  frame_k", "END",
    "SIG   sig=6 target=88 sender_pid=2 sender_tid=2 comm=killer code=0 extra target_comm=App",
    "USTACK", "  u1", "# comment", "  u2",
)})
case("sigtrace-not-watchdog", {"sigtrace.txt": "SIG15 t=1 sender_pid=1 sender_tid=1 sender_comm=x y=z target_pid=2 target_comm=Foo code=0\nustack:\n a\n"})
CTL = "controller-runs/app-h85-I-20261121T120000Z-00cafe"


def ctlcase(name, app_stderr=None, cgroup=None, files=None, ctl_files=None, **kw):
    """a run whose launch record names a runner-written controller folder in the state folder"""
    files = dict(files or {})
    files.setdefault("run/launch.stdout", json.dumps({"controller": "@STATE@/" + CTL, "installed": True}) + "\n")
    sf = dict(kw.pop("state_files", None) or {})
    for rel, data in (ctl_files or {}).items():
        sf[CTL + "/" + rel] = data
    if app_stderr is not None:
        sf[CTL + "/app.stderr"] = app_stderr
    if cgroup is not None:
        sf[CTL + "/unit-cgroup.json"] = json.dumps({"cgroup": {"unit": "u", "files": cgroup}})
    args = {"controller_state": "@STATE@"}
    args.update(kw.pop("args", None) or {})
    case(name, files, state_files=sf, args=args, subst=["run-001/run/launch.stdout"], **kw)


ctlcase("daemon-reaped-loop", lines(
    "linux-display daemon-spawn tag=notifyd pid=10",
    "linux-display daemon-reaped idx=0 tag=notifyd waited=10 status=000b",
    "linux-display daemon-spawn tag=notifyd pid=11",
    "linux-display daemon-reaped idx=1 waited=11 status=0100",
    "linux-display daemon-reaped idx=2 tag=tccd waited=12 status=0009",
    "linux-display daemon-reaped idx=3 tag=tccd waited=13 status=zz",
    "linux-display daemon-reaped idx=4 waited=14 status=007f",
    "linux-display daemon-reaped idx=5 waited=15 status=0189",
    "linux-display daemon-reaped idx=6 waited=15 status=0189",
))
ctlcase("daemon-respawn-loop", lines(*["linux-display daemon-spawn tag=lsd pid=%d" % (100 + i) for i in range(4)]))
ctlcase("server-died-signal", "frostline-server-died pid=7 status=-1 signal=SIGSEGV generation=1 t=12.5s teardown=False\n")
ctlcase("server-died-exit", "frostline-server-died pid=7 status=3 signal=- generation=1 t=12.5s teardown=False\n")
ctlcase("server-died-teardown", "frostline-server-died pid=7 status=0 signal=- generation=1 t=12.5s teardown=True\n")
ctlcase("controller-limit-hits", lines(
    "frostline-limit-hit name=unit-pids lane=canon pid=7 proc=App value=100 limit=100 real=unbounded action=hit n=2 t_us=5",
    "frostline-limit-hit name=made-up-limit lane=lab9 pid=8 proc=DisplayHost value=3 limit=3 real=3 action=hit n=1 t_us=6",
    "frostline-limit-hit name=unit-memory lane=canon proc=x value=75 limit=100 action=high-water n=1",
    "frostline-limit-hit lane=canon",
    "frostline-limit-hit name=Bad_Name value=1",
))
ctlcase("controller-cgroup-oom", cgroup={"memory.events": "low 0\nhigh 0\nmax 3\noom 2\noom_kill 2\n", "pids.events": "max 0\n"})
ctlcase("controller-cgroup-pids", cgroup={"memory.events": "oom_kill 0\n", "pids.events": "max 5\n"})
ctlcase("controller-cgroup-garbage", cgroup={"memory.events": "oom_kill x\noom_kill -3\n", "pids.events": 7})
# D367 (#3039): the runner's copy of darlingserver's own fatal-signal line, made at its death, names the thread, fault address or sender
ctlcase("controller-server-fatal-worker", app_stderr="frostline-server-died pid=7 status=-11 signal=SIGSEGV generation=2 t=46.9s teardown=False\n"
        "frostline-server-fatal pid=7 sig=11 code=1 addr=0x838 sender_pid=0 tid=812 thread=worker\n")
ctlcase("controller-server-fatal-sent", app_stderr="frostline-server-died pid=7 status=-11 signal=SIGSEGV generation=2 t=46.9s teardown=False\n"
        "frostline-server-fatal pid=7 sig=11 code=-6 addr=0x3e9 sender_pid=4242 tid=812 thread=worker\n")
ctlcase("controller-server-fatal-none", app_stderr="frostline-server-died pid=7 status=-6 signal=SIGABRT generation=1 t=3.0s teardown=False\n"
        "frostline-server-fatal pid=7 line=none\n")
# SEC-3056 F2: a queued signal's sender pid is the sender's own choice; F4: a line for another signal is not this death's
ctlcase("controller-server-fatal-queued", app_stderr="frostline-server-died pid=7 status=-11 signal=SIGSEGV generation=2 t=46.9s teardown=False\n"
        "frostline-server-fatal pid=7 sig=11 code=-1 addr=0x3e9 sender_pid=4242 tid=812 thread=worker\n")
ctlcase("controller-server-fatal-other-sig", app_stderr="frostline-server-died pid=7 status=-6 signal=SIGABRT generation=2 t=46.9s teardown=False\n"
        "frostline-server-fatal pid=7 sig=11 code=1 addr=0x838 sender_pid=0 tid=812 thread=worker\n")
ctlcase("controller-server-fatal-other-pid", app_stderr="frostline-server-died pid=7 status=-11 signal=SIGSEGV generation=1 t=3.0s teardown=False\n"
        "frostline-server-fatal pid=8 sig=11 code=1 addr=0x838 sender_pid=0 tid=812 thread=worker\n")
ctlcase("controller-bad-name", ctl_files={}, files={"run/launch.stdout": json.dumps({"controller": "@STATE@/controller-runs/other", "installed": True}) + "\n"})

case("exit-trace-codes", {"stderr.log": lines(
    "darling: exit-trace status=0 tid=1 pc=0x10",
    "darling: exit-trace status=139 tid=2 pc=0x180034f44",
    "darling: exit-trace-frame tid=2 frame=0 fp=0x1 lr=0x2",
    "darling: exit-trace status=3 tid=3 pc=0x30",
)}, mtimes={})
case("exit-real-child-signal", {"stderr.log": lines(
    "linux-display real-child pid=10 waited=10 status=0000",
    "linux-display real-child pid=11 waited=11 status=0600",
    "linux-display real-child pid=12 waited=12 status=0086",
    "linux-display bootstrap-stage image pid=13 waited=13 status=0009 killed=1",
)})
case("exit-stage-image-only", {"stderr.log": "linux-display bootstrap-stage image pid=13 waited=13 status=0009 killed=0\n"})
case("exit-real-child-zero", {"stderr.log": "linux-display real-child pid=10 waited=10 status=0000\n"}, args={"session": {"state": "ready"}})
case("session-app-exit-signal", {"session.json": json.dumps({"state": "ended", "app_exit": {"pid": 5, "exit_signal": "SIGABRT", "exit_status": None}})})
case("session-app-exit-code", {"session.json": json.dumps({"state": "ended", "app_exit": {"pid": 5, "exit_signal": None, "exit_status": 3}})})
case("session-app-exit-clean", {"session.json": json.dumps({"state": "ended", "app_exit": {"pid": 5, "exit_signal": None, "exit_status": 0}})})
case("session-ok-ready", {"session.json": json.dumps({"state": "ready", "app": {"display": "Pretty", "bundle_id": ["a", {"b": 1}], "version": 1.5}})})
case("session-ok-ended-ui-false", {"session.json": json.dumps({"state": "ended", "ui": False})})
case("session-failed-timeout", {"session.json": json.dumps({"state": "failed", "reason": "Timed out waiting for the app"})})
case("session-failed-other", {"session.json": json.dumps({"state": "failed", "reason": "disk full"})})
case("session-runsh-exit", {"session.json": json.dumps({"state": "ready", "runsh_exit": 2})})
case("session-not-a-dict", {"session.json": "[1,2]"})
case("session-given", {"x.log": "nothing\n"}, args={"session": {"state": "failed", "reason": "no first ui", "device": "dev9", "app": {"source": "/a/B.app"}}})

# ------------------------------------------------------------------------------------------------ anomalies
case("anomalies-every-shape", {"stderr.log": lines(
    "linux-display bootstrap-reply routine=207 service=com.apple.mobile.keybagd decoded=1 error=124 provided=0 rc=0 n=1 sender=500",
    "linux-display bootstrap-reply routine=207 service=com.apple.ok error=0 rc=0 sender=500",
    "linux-display bootstrap-reply routine=207 service=com.apple.rc error=0 rc=5 sender=501",
    "linux-display bootstrap-reply routine=207 service=com.apple.noerr rc=5",
    "linux-display bootstrap-reply foo",
    "linux-display bootstrap-reply routine=1 svc=2",
    "bootstrap_look_up of com.apple.foo.service failed with 1102",
    "bootstrap lookup \"com.apple.bar\" not found",
    "xpc connection to 'com.apple.xpc.baz' invalid",
    "mach port \"com.apple.mach.q\" failed",
    "Unable to bootstrap_check_in() to namedDelegatePort 'com.apple.checkin.port'",
    "NSCocoaErrorDomain Code=4097 \"connection to service named com.apple.nsurlsessiond\"",
    "NSCocoaErrorDomain Code=4099",
    "darlingserver: mach-msg-error stage=send mr=0x10000003 msgh_id=-2 port=0x5 pid=500 n=3",
    "darlingserver: mach-msg-error stage=recv mr=0x1 msgh_id=7 port=0x5 pid=999 n=1",
    "Unimplemented syscall (451)",
    "Unimplemented syscall (99999)",
    "Unimplemented machdep trap (3)",
    "darling: unknown-syscall nr=444 n=2 caller=libx.dylib+0x10",
    "darling: unknown-machdep-trap nr=9 n=1 caller=libx.dylib+0x10",
    "got ENOSYS from foo",
    "read failed: Function not implemented",
    "errno=78 on mmap",
    "errno 38 again",
    "an 'invalid' thing without a service name",
    "plain xpc mention",
    "linux-display launched actual-child pid=500",
), "session.json": json.dumps({"state": "ended"})})
case("anomalies-1102-word", {"stderr.log": "lookup of com.apple.foo (1102) failed via xpc 'com.apple.foo'\nxpc 1102 'com.apple.zed.service'\n"})
case("anomalies-cap-over-50", {"stderr.log": "".join("Unimplemented syscall (%d) idx %d\n" % (i % 3 + 440, i) for i in range(120))})
case("anomalies-long-excerpts", {"stderr.log": "".join("Unimplemented syscall (451) " + "word%d " % i * 60 + "\n" for i in range(8))})

# ------------------------------------------------------------------------------------------------ fatal text, timeouts
case("fatal-uncaught-exception", {"stderr.log": lines(
    "2026-11-30 app[12:3] Terminating app due to uncaught exception 'NSInvalidArgumentException', reason: '-[X foo]: unrecognized selector'",
    "Fatal error: Index out of range",
)})
case("fatal-swift-error", {"stderr.log": "Demo/App.swift:10: Fatal error: Unexpectedly found nil\n"})
case("fatal-assertion", {"stderr.log": "Assertion failed: (x > 0), function f, file a.c, line 3.\n"})
case("fatal-abort-word", {"stderr.log": "libc++abi: terminating due to uncaught exception of type std::runtime_error: abort me\n"})
case("fatal-bug-in-client", {"stderr.log": "BUG IN CLIENT OF LIBDISPATCH: Invalid wlh state\n"})
case("fatal-exc-line", {"stderr.log": "EXC_BAD_ACCESS (code=1, address=0x0) in thread\n"})
case("fatal-js", {"stderr.log": lines("Unhandled JS Exception: undefined is not an object (evaluating 'a.b')", "RCTRedBox something: Invariant Violation")})
case("fatal-js-redbox", {"stderr.log": "RCTRedBox [error]: boom\n"})
case("fatal-displayhost", {"stderr.log": lines("linux-display fatal bootstrap-interface-serial", "linux-display fatal bootstrap-request-bound=7")})
case("fatal-secret-in-line", {"stderr.log": "Fatal error: token=abc123def456ghi789 failed for secret hunter2zzz and AKIAABCDEFGHIJKLMNOP\n"}, args={"secrets": ["hunter2zzz"]})
case("timeout-timeline-no-ui", {"timeline.jsonl": lines(
    json.dumps({"event": "start"}), json.dumps({"event": "end", "reason": "no-first-ui timeout after 120s"}), "garbage{", json.dumps([1])),
    "session.json": json.dumps({"state": "failed"})})
case("timeout-timeline-with-ui", {"timeline.jsonl": lines(json.dumps({"event": "first-ui"}), json.dumps({"event": "end", "reason": "timeout"})),
                                  "session.json": json.dumps({"state": "ended"})})
case("timeout-timeline-run-dir", {"run/timeline.jsonl": lines(json.dumps({"event": "end", "reason": "stall detected"}))})
case("timeout-timeline-reason-not-timeout", {"timeline.jsonl": lines(json.dumps({"event": "stopped", "reason": "user"}))})
case("timeout-plan", {"stderr.log": lines("input plan t1 timed out after 5s", "plan-timeout hit")})
case("timeout-agent-call", {"agent-calls.jsonl": lines(
    json.dumps({"argv": ["tap", "x"], "result": {"ok": False, "error": "timeout", "message": "tap timed out"}}),
    json.dumps({"argv": [], "result": {"ok": False, "error": "timeout", "message": "empty argv"}}),
    json.dumps({"argv": ["look"], "result": {"nodes": [{"type": "Button", "label": "Go", "id": "go"}]}}),
    "oops",
)})
case("timeout-agent-call-no-argv", {"agent-calls.jsonl": json.dumps({"result": {"ok": False, "error": "timeout"}}) + "\n"})
case("timeout-session-ui-false", {"session.json": json.dumps({"state": "ready", "ui": False})})
case("hang-watchdog-and-plan", {"stderr.log": "input plan p9 timed out\n", "sigtrace.txt": "SIG9 t=1 sender_pid=1 sender_tid=1 sender_comm=wd x target_pid=3 target_comm=App code=-2\n"})

# ------------------------------------------------------------------------------------------------ the ui state
TREE = {"nodes": [
    {"type": "Window", "id": "root", "frame": [0, 0, 390, 844], "children": [
        {"type": "Button", "label": "Sign in", "id": "login", "frame": {"x": 1, "y": 2, "w": 3, "h": 4}, "button": True, "focused": True},
        {"type": "TextField", "label": "Password", "value": "hunter22", "secure": True, "frame": {"x": 1, "y": 2, "width": 3, "height": 4}, "isFirstResponder": True, "id": "pw", "extra": "x"},
        {"type": "Alert", "title": "Delete?", "message": "This cannot be undone", "buttons": [{"label": "Cancel"}, "OK", None, {"x": 1}], "frame": [1, 2, 3, 4]},
        {"type": "ActionSheet", "label": "Pick", "children": [{"type": "Button", "label": "One"}, {"role": "button", "title": "Two"}, {"button": True}, "str", {"type": "Text", "label": "t"}]},
        {"type": "View", "isAlert": True, "title": "sys", "traits": ["Focused", "Editing"]},
        {"type": "Cell", "traits": "selected editing", "frame": [1, 2, "x", 4], "rect": [1.5, 2, 3, 4]},
    ]},
    {"role": "Toast", "text": "Saved", "identifier": "toast1"},
], "alerts": [{"type": "permission", "title": "Allow?", "message": "m", "buttons": ["Yes", "No"], "frame": [1, 2, 3, 4]}, "Disk almost full", 7]}
case("ui-tree-rich", {"ui-tree.json": json.dumps(TREE), "session.json": json.dumps({"state": "ready"})}, mtimes={"ui-tree.json": T0 + 5})
case("ui-tree-list-root", {"look-tree.json": json.dumps([{"type": "A", "children": [{"type": "B", "subviews": [{"type": "C"}]}]}, 3, "x"]),
                           "ax-tree.json": json.dumps({"type": "Root", "elements": [{"type": "Sheet"}]})},
     mtimes={"look-tree.json": T0 + 2, "ax-tree.json": T0 + 9})
case("ui-tree-dict-root-with-alerts", {"tree.json": json.dumps({"type": "App", "alerts": ["a", {"title": "b"}] * 8})})
case("ui-tree-scalar-ignored", {"ui-tree.json": "5", "other-tree.json": json.dumps({"type": "X"})}, mtimes={"ui-tree.json": T0 + 3, "other-tree.json": T0 + 1})
case("ui-tree-from-transcript", {"agent-calls.jsonl": lines(
    json.dumps({"argv": ["ui-tree"], "result": {"nodes": [{"type": "Text", "label": "Hello", "secure": "true", "value": "s3cret"}]}}),
    json.dumps({"argv": ["find", "x"], "result": {"nodes": [{"type": "Button", "label": "Later"}]}}),
)})
case("ui-tree-many-views", {"ui-tree.json": json.dumps({"nodes": [{"type": "V%d" % i, "label": "l%d" % i, "children": [{"type": "c"}], "button": True} for i in range(40)]})})
case("ui-tree-secret-values", {"ui-tree.json": json.dumps({"nodes": [{"type": "Text", "label": "token=abcdef0123456789abcd", "value": "hunter22", "identifier": "k"},
                                                                       {"type": "Field", "label": "x" * 400, "value": "y" * 300}]})}, args={"secrets": ["hunter22"]})
frames_mt = {}
fr = {}
for i, name in enumerate(["a.png", "b.jpg", "c.jpeg", "d.png", "display.rgba", "sub/e.png", "f.PNG"]):
    fr[name] = b"\x89PNG" + bytes([i]) * (10 + i)
    frames_mt[name] = T0 + i * 1.25 if i != 3 else T0 + 1.25
case("frames-last-three", fr, mtimes=frames_mt)
case("frames-none-ui-empty", {"x.log": "hello\n"})

# ------------------------------------------------------------------------------------------------ maps and symbols
case("symbols-json-shapes", {"shared-cache-a.json": json.dumps({"libxpc.dylib": {"0x34f44": "xpc_sym", "bad": "x", "0x10": ""}, "0x1000": "flat_sym", "/p/Foo": {"16": "dec16"}}),
                             "symmap.json": "[1]", "symbols-b.json": "{bad",
                             "stderr.log": lines("darling: native-fault tid=1 signal=11 code=1 pc=0x1000 lr=0x20",
                                                 "darling: native-fault-symbol tid=1 what=pc addr=0x1 image=libxpc.dylib offset=0x34f48")})
case("symbols-text-nm-image", {"stderr.log": lines("darling: native-fault tid=1 signal=11 code=1 pc=0x2010 lr=0x2020"),
                               "maps.txt": "2000-3000 r-xp 00001000 00:00 0 /lib/libfoo.dylib\n",
                               "symbols.syms": lines("libfoo.dylib:", " 0x1000 T _foo_start", "libfoo.dylib+0x1020 _foo_two", "0x10000 T abs_sym")})
case("maps-many-regions", {"stderr.log": "darling: native-fault tid=1 signal=11 code=1 pc=0x7f0000100000 lr=0x7f0000001010\n",
                           "maps-1.txt": lines("7f0000000000-7f0000002000 r-xp 00000000 00:00 0 /a/liba.so", "7f0000100000-7f0000200000 r-xp 00010000 00:00 0 /a/libb.so",
                                               "7f0000200000-7f0000300000 r--p 00020000 00:00 0 /a/libb.so")})

# ------------------------------------------------------------------------------------------------ redaction and line limits
PEM = "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEAxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx\nabcdefghijklmnopqrstuvwxyz0123456789ABCDEFGHIJKLMN==\n-----END RSA PRIVATE KEY-----\n"
case("redact-shapes-and-pem", {"stderr.log": "Unimplemented syscall (451) Authorization: Bearer abcdefghijklmnop1234\n" + PEM +
                               "Fatal error: cookie: session=abc123 AIzaSyA1234567890123456789012345678901234 eyJhbGciOi.eyJzdWIiOiJ4.sig_nature_x\n"
                               "Unimplemented syscall (452) mail me@real.com ip 8.8.8.8 and 10.0.0.1 ghp_abcdefghijklmnopqrstuvwxyz0123\n"
                               "frostline-text-cmd hunter2 something\n"})
case("redact-pem-inline", {"stderr.log": lines("-----BEGIN PRIVATE KEY----- aGVsbG8= -----END PRIVATE KEY-----", "Fatal error: after key", "-----BEGIN EC PRIVATE KEY-----", "AAAA", "ZZZZ", "Fatal error: inside the key block?", "-----END EC PRIVATE KEY-----", "Fatal error: done")})
case("redact-private-key-unclosed", {"stderr.log": lines("Fatal error: before", "-----BEGIN PRIVATE KEY-----", "QUJDREVGRw==", "plain after unclosed")})
case("redact-long-lines", {"stderr.log": "Fatal error: " + "x" * 9000 + "\n" + "Fatal error: short one\n" + ("Unimplemented syscall (1) " + "y" * 9000 + "\n")})
case("redact-secrets-known", {"stderr.log": lines("Fatal error: password hunter22 for user bob", "Unimplemented syscall (451) via hunter22")},
     args={"secrets": ["hunter22", "bob"]})
case("redact-secrets-in-session", {"session.json": json.dumps({"state": "failed", "reason": "login failed for hunter22", "device": "hunter22-dev", "app": {"source": "/x/hunter22.app", "bundle_id": "hunter22", "version": "9"}})},
     args={"secrets": ["hunter22"]})
case("redact-mono-us-suffix", {"stderr.log": "Fatal error: boom mono_us=1234567\nUnimplemented syscall (451) mono_us=99 mono_us=88\n mono_us=5\n"})
case("lines-crlf-and-binary", {"stderr.log": "Fatal error: crlf line\r\nUnimplemented syscall (451)\r\n", "bin.log": b"\x00\x01Fatal error: binary\n"})
case("lines-invalid-utf8", {"stderr.log": b"Fatal error: bad \xff\xfe bytes \xc3\n"})

# ------------------------------------------------------------------------------------------------ big files and discovery
head = "".join("head %d\n" % i for i in range(3))
big_mid = "mid filler line xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx\n" * 40000
case("logs-3mib-head-and-tail", {"stderr.log": head + "Unimplemented syscall (451) at the head\n" + big_mid + "Unimplemented syscall (452) in the tail\nFatal error: last words\n"})
case("logs-3mib-no-final-newline", {"stderr.log": head + big_mid + "Unimplemented syscall (452) cut here"})
case("logs-5mib-head-only", {"stderr.log": "Unimplemented syscall (451) head\n" + big_mid * 2 + "Fatal error: unreachable tail\n"})
case("logs-2mib-exact-boundary", {"stderr.log": ("Unimplemented syscall (451) pad\n" + "z" * 98 + "\n") * 20000})
case("discovery-deep-and-hidden", {
    "a/b/c/d/e/f/deep.log": "Fatal error: depth six\n", "a/b/c/d/e/ok.log": "Unimplemented syscall (451) depth five\n",
    ".hidden/x.log": "Fatal error: hidden\n", "__pycache__/x.log": "Fatal error: pycache\n",
    "link-compile.stderr": "Fatal error: build\n", "app.dylib": b"\x00Fatal error",
    "noext": "Unimplemented syscall (451) in a file without extension\n", "n.out": "Unimplemented syscall (451) dot out\n",
    "x.stderr": "Unimplemented syscall (453)\n",
    "sigkill-notes.txt": "plain\n", "result.json": "{}", "memory.events": "oom_kill 3\n", "pids.events": "max 9\n"})
case("discovery-over-96-files", {"f%03d.log" % i: "Unimplemented syscall (%d) file %d\n" % (400 + i % 7, i) for i in range(110)})
case("discovery-priorities", {"stderr.log": "Unimplemented syscall (1) A\n", "z.log": "Unimplemented syscall (2) B\n", "a.crash": "Process: P [1]\n", "maps-x.txt": "1-2 r-xp 0 00:00 0 /a\n",
                              "sym.txt": "x\n", "other.dat": "Unimplemented syscall (3) C\n", "timeline.jsonl": "{}\n", "supervisor.log": "Unimplemented syscall (4) D\n"})
case("discovery-subdir-extra-dirs", {"x/ui-tree.json": json.dumps({"type": "Z"}), "x/stderr.log": "Fatal error: nested\n"})

# ------------------------------------------------------------------------------------------------ links
case("links-symlink-file-and-dir", {"stderr.log": "Unimplemented syscall (451) real\n"}, symlinks=[
    {"path": "run-001/evil.log", "target": "/etc/passwd"}, {"path": "run-001/evildir", "target": "/etc"}, {"path": "run-001/ui-tree.json", "target": "/etc/hostname"},
    {"path": "run-001/session.json", "target": "/etc/hostname"}])
case("links-hardlink", {"stderr.log": "Unimplemented syscall (451) real\n", "other.log": "x\n"}, hardlinks=[["run-001/stderr.log", "run-001/twin.log"]])
case("links-symlinked-run", {}, symlinks=[{"path": "link-run", "target": "@STATE@/run-001"}], run="link-run", mkrun=False, state_files={"run-001/stderr.log": "x\n"})
case("links-missing-run", {}, run="run-nowhere", mkrun=False)
case("links-run-is-file", {}, run="afile", mkrun=False, state_files={"afile": "x"})

# ------------------------------------------------------------------------------------------------ the layer a failure is put on
case("hint-segv-unattributable", {"stderr.log": "darling: native-fault tid=1 signal=11 code=1 pc=0x10 lr=0x20\n"})
case("hint-runtime-image-top", {"stderr.log": lines(
    "darling: native-fault-symbol tid=1 what=pc addr=0x180001000 image=libsystem_kernel.dylib offset=0x1000",
    "darling: native-fault tid=1 signal=11 code=1 pc=0x180001000 lr=0x1")})
case("hint-runtime-image-but-app-exception", {"stderr.log": lines(
    "darling: abort-reason kind=abort pid=9 ns=8 code=0x1 flags=0x0 reason=Terminating app due to uncaught exception",
    "darling: native-fault-symbol tid=1 what=pc addr=0x180001000 image=libsystem_kernel.dylib offset=0x1000",
    "darling: native-fault tid=1 signal=6 code=0 pc=0x180001000 lr=0x1")})
case("hint-crash-no-frames-enosys", {"session.json": json.dumps({"state": "ended", "app_exit": {"pid": 5, "exit_signal": "SIGSEGV"}}),
                                     "stderr.log": "Unimplemented syscall (451)\n"})
case("hint-crash-no-frames-xpc-misses", {"session.json": json.dumps({"state": "ended", "app_exit": {"pid": 5, "exit_signal": "SIGBUS"}}),
                                         "stderr.log": "".join("bootstrap_look_up of com.apple.svc%d failed 1102\n" % i for i in range(3))})
case("hint-app-crash-attributable", {"stderr.log": lines(
    "darling: native-fault-symbol tid=1 what=pc addr=0x104002114 image=/Applications/Hello.app/Hello offset=0x2114",
    "darling: native-fault tid=1 signal=11 code=1 pc=0x104002114 lr=0x1", "Unimplemented syscall (451)")})
case("hint-daemon-named", {"stderr.log": "frostline-server-died pid=1 status=1 signal=- generation=1 t=1.0s teardown=False\n"})
case("hint-limit-in-app-log-only", {"stderr.log": "frostline-limit-hit name=unit-pids lane=canon pid=7 proc=App value=100 limit=100 action=hit n=2\n"})
case("hint-timeout-with-misses", {"stderr.log": "input plan x timed out\nUnimplemented syscall (451)\nbootstrap_look_up of com.apple.q failed 1102\n"})
case("hint-signature-simple-abort", {"stderr.log": lines("frostline-abort pid=5 caller=__simple_abort+0x10", "Fatal error: x")})
case("hint-signature-attributegraph", {"stderr.log": lines("darling: native-fault-symbol tid=1 what=pc addr=0x1 image=AttributeGraph offset=0x2bd64",
                                                           "darling: native-fault tid=1 signal=5 code=1 pc=0x1 lr=0x2")})
case("hint-signature-workloop", {"stderr.log": lines("darling: native-fault-symbol tid=1 what=pc addr=0x1 image=libdispatch.dylib offset=0x273e4",
                                                     "darling: native-fault tid=1 signal=11 code=1 pc=0x1 lr=0x2")})

# ------------------------------------------------------------------------------------------------ the output budget
many_lines = lines(*["Unimplemented syscall (%d) %s" % (400 + i, ("w%d" % i) * 150) for i in range(80)])
case("budget-over-128k", {"stderr.log": many_lines,
                          "session.json": json.dumps({"state": "ended", "app": {"source": "/a/B.app", "bundle_id": ["b" * 7000] * 40, "version": "1"}}),
                          "ui-tree.json": json.dumps({"nodes": [{"type": "V%d" % i, "label": "L" * 100} for i in range(30)]})})
case("budget-over-128k-frames", {"stderr.log": many_lines + "darling: native-fault tid=1 signal=11 code=1 pc=0x10 lr=0x20\n" + "".join("darling: native-fault-frame tid=1 frame=%d fp=0x1 lr=0x%x\n" % (i, 0x1000 + i) for i in range(40)),
                                 "session.json": json.dumps({"state": "ended", "app": {"source": "/a/B.app", "bundle_id": ["b" * 7000] * 40, "version": "1"}}),
                                 "ui-tree.json": json.dumps({"nodes": [{"type": "V%d" % i, "label": "L" * 100} for i in range(30)]})})
case("budget-deadline-zero", {"stderr.log": "Fatal error: x\n"}, analysis_seconds=0)

# ------------------------------------------------------------------------------------------------ the engine: who may name what
FWD = {"frostline-agent/forward/f1.ended.json": json.dumps({"id": "f1", "reach": "r", "name": "metro.test", "session": "S1", "why": "x", "ended_at": 4102444800.0}),
       "frostline-agent/forward/f2.ended.json": json.dumps({"id": "f2", "reach": "r", "name": "other", "session": "S2", "why": "x", "ended_at": 4102444800.0}),
       "frostline-agent/forward/f3.ended.json": json.dumps({"id": "f3", "reach": "r", "name": None, "session": "S1", "why": "x", "ended_at": 4102444800.0}),
       "frostline-agent/forward/f4.json": "not json"}
ENG = {"state": "@STATE@", "runs": "@STATE@/runs", "device": "solo", "human": True}
case("engine-active-session-extra-roots", {"stderr.log": "Fatal error: in the run folder\n", "session.json": json.dumps({"state": "failed", "app_run": "@STATE@/leak"})},
     run="runs/r1", via="engine", human=True, state_files={
         "app_run/stderr.log": lines("darling: native-fault tid=1 signal=11 code=1 pc=0x10 lr=0x20"), "app_run/maps.txt": "0-100 r-xp 0 00:00 0 /a/libz.so\n",
         "frames/shot1.png": b"PNG1", "frames/shot2.png": b"PNG2", "leak/stderr.log": "Fatal error: leaked\n", **FWD},
     mtimes={"state:frames/shot1.png": T0, "state:frames/shot2.png": T0 + 3},
     req={**ENG, "active": {"id": "S1", "run": "@STATE@/runs/r1", "state": "failed", "app_run": "@STATE@/app_run", "frames": "@STATE@/frames", "device": "solo"},
          "forward_dir": "@STATE@/frostline-agent/forward", "secrets": ["hunter2"]})
case("engine-active-other-run-no-forwards", {"stderr.log": "Unimplemented syscall (451)\n"}, run="runs/r2", via="engine", state_files={"app_run/stderr.log": "Fatal error: not mine\n", **FWD},
     req={**ENG, "human": False, "active": {"id": "S1", "run": "@STATE@/runs/r1", "app_run": "@STATE@/app_run"}})
case("engine-saved-session-no-extra-roots", {"stderr.log": "Unimplemented syscall (451)\n", "session.json": json.dumps({"state": "failed", "reason": "timed out", "app_run": "@STATE@/app_run", "frames": "@STATE@/frames", "device": "dd"})},
     run="runs/r3", via="engine", state_files={"app_run/stderr.log": "Fatal error: outside\n", "frames/x.png": b"PNG"}, req={**ENG, "human": False, "device": "dd"})
case("engine-not-in-runs-folder", {"stderr.log": "Fatal error: elsewhere\n", "session.json": json.dumps({"state": "failed"})}, run="elsewhere/r4", via="engine", req={**ENG, "human": False})
case("engine-forward-only-for-named", {"stderr.log": "x\n"}, run="runs/r5", via="engine", state_files=FWD,
     req={**ENG, "human": False, "active": {"id": "S2", "run": "@STATE@/runs/r5"}, "forward_dir": "@STATE@/frostline-agent/forward"})
case("engine-active-without-run", {"stderr.log": "x\n"}, run="runs/r6", via="engine", req={**ENG, "human": False, "active": {"id": "S2"}})
case("engine-symlinked-run", {}, run="runs/linked", via="engine", mkrun=False, symlinks=[{"path": "runs/linked", "target": "@STATE@/real"}],
     state_files={"real/stderr.log": "x\n", "runs/.keep": ""}, req={**ENG, "human": False})
case("engine-missing-run", {}, run="runs/gone", via="engine", mkrun=False, state_files={"runs/.keep": ""}, req={**ENG, "human": False})
case("engine-controller-run", {"run/launch.stdout": json.dumps({"controller": "@STATE@/controller-runs/app-h85-I-20261121T120000Z-00cafe", "installed": True}) + "\n"},
     run="runs/r7", via="engine", human=True, subst=["runs/r7/run/launch.stdout"],
     state_files={"controller-runs/app-h85-I-20261121T120000Z-00cafe/app.stderr": "frostline-server-died pid=7 status=-1 signal=SIGSEGV generation=1 t=1.5s teardown=False\n",
                  "controller-runs/app-h85-I-20261121T120000Z-00cafe/unit-cgroup.json": json.dumps({"cgroup": {"files": {"memory.events": "oom_kill 1\n"}}})},
     modes={"controller-runs": 0o700}, req={**ENG})
case("engine-extra-root-symlink-and-outside", {"stderr.log": "Unimplemented syscall (451)\n"}, run="runs/r8", via="engine",
     symlinks=[{"path": "linkdir", "target": "@STATE@/app_run"}], state_files={"app_run/stderr.log": "Fatal error: via link\n", "ok_frames/a.png": b"P"},
     mtimes={"state:ok_frames/a.png": T0},
     req={**ENG, "human": False, "active": {"id": "S1", "run": "@STATE@/runs/r8", "app_run": "@STATE@/linkdir", "frames": "@STATE@/ok_frames"}})
case("engine-extra-root-outside-state", {"stderr.log": "Unimplemented syscall (451)\n"}, run="runs/r9", via="engine", state_files={"x": "y"},
     req={**ENG, "human": False, "active": {"id": "S1", "run": "@STATE@/runs/r9", "app_run": "/etc", "frames": "@STATE@/../elsewhere", "other": 1}})

# ------------------------------------------------------------------------------------------------ the corners the first pass missed
ctlcase("controller-not-installed", files={"run/launch.stdout": json.dumps({"controller": "@STATE@/" + CTL, "installed": False}) + "\n" + json.dumps({"controller": 5, "installed": True}) + "\n"},
        app_stderr="frostline-server-died pid=7 status=-1 signal=SIGSEGV generation=1 t=12.5s teardown=False\n")
ctlcase("controller-name-not-matching", files={"run/launch.stdout": json.dumps({"controller": "@STATE@/controller-runs/app-h85-I-bad", "installed": True}) + "\n"},
        state_files={"controller-runs/app-h85-I-bad/app.stderr": "frostline-server-died pid=7 status=-1 signal=SIGSEGV generation=1 t=12.5s teardown=False\n"})
ctlcase("controller-symlinked", files={"run/launch.stdout": json.dumps({"controller": "@STATE@/controller-runs/app-h85-I-20261121T120000Z-00beef", "installed": True}) + "\n"},
        state_files={"real-ctl/app.stderr": "frostline-server-died pid=7 status=-1 signal=SIGSEGV generation=1 t=12.5s teardown=False\n"},
        symlinks=[{"path": "controller-runs/app-h85-I-20261121T120000Z-00beef", "target": "@STATE@/real-ctl"}])
ctlcase("controller-missing", files={"run/launch.stdout": json.dumps({"controller": "@STATE@/controller-runs/app-h85-I-20261121T120000Z-00dead", "installed": True}) + "\n"})
ctlcase("controller-second-row-wins", files={"run/launch.stdout": "not json\n" + json.dumps({"controller": "@STATE@/" + CTL, "installed": True}) + "\n" + json.dumps({"controller": "@STATE@/other", "installed": True}) + "\n"},
        app_stderr="linux-display daemon-spawn tag=lsd pid=1\n")
ctlcase("controller-noise-files", app_stderr="frostline-limit-hit name=unit-pids lane=canon pid=7 proc=App value=1 limit=1 action=hit n=1\n",
        ctl_files={"extra.log": "Fatal error: not scanned\n", "unit-cgroup.json": json.dumps({"cgroup": {"files": {"memory.events": "oom_kill 4\n" + "x" * 9000}}})})
case("extras-missing-and-symlink", {"stderr.log": "Unimplemented syscall (451)\n"}, args={"extra_roots": {"gone": "@STATE@/nowhere", "link": "@STATE@/lnk", "empty": "", "file": "@STATE@/afile", "same": "@STATE@/run-001", "ok": "@STATE@/okdir"}},
     state_files={"afile": "x", "okdir/stderr.log": "Fatal error: from okdir\n", "okdir/x.png": b"P", "real/a.log": "x\n"}, symlinks=[{"path": "lnk", "target": "@STATE@/real"}],
     mtimes={"state:okdir/x.png": T0})
case("extras-labelled-controller", {"stderr.log": "x\n"}, args={"extra_roots": {"controller": "@STATE@/xx"}}, state_files={"xx/stderr.log": "Fatal error: skipped\n"})
case("nf-same-tid-after-fault", {"stderr.log": lines(
    "darling: native-fault tid=5 signal=11 code=1 pc=0x10 lr=0x20",
    "darling: native-fault-addr tid=5 pid=9 signal=11 code=1 addr=0x40 exe=Late",
    "darling: native-fault-symbol tid=5 what=pc addr=0x10 image=dyld offset=0x10",
    "darling: native-fault-symbol tid=5 what=pc addr=0x11 image=dyld offset=0x11")})
case("nf-signal-zero", {"stderr.log": "darling: native-fault tid=5 signal=0 code=0 pc=0x10 lr=0x20\n"})
case("nf-unknown-signal", {"stderr.log": "darling: native-fault tid=5 signal=64 code=0 pc=0x10 lr=0x20\n"})
case("nf-from-displayhost-log", {"displayhost.log": "darling: native-fault tid=5 signal=11 code=1 pc=0x10 lr=0x20\n", "server.log": "Unimplemented syscall (451)\n"})
case("exit-signal-abort", {"stderr.log": lines("linux-display real-child pid=10 waited=10 status=0006", "darling: exit-trace status=134 tid=1 pc=0x10")})
case("exit-signal-segv-with-pc", {"stderr.log": "darling: exit-trace status=139 tid=1 pc=0x1000\n"})
case("ok-but-truncated", {**{"f%03d.log" % i: "x\n" for i in range(100)}, "session.json": json.dumps({"state": "ended"})})
case("pem-end-without-begin", {"stderr.log": lines("Fatal error: first", "QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVo=", "QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVo=", "-----END PRIVATE KEY-----", "Fatal error: second")})
case("text-cmd-marker", {"stderr.log": "Fatal error: frostline-text-cmd tap secret\nFatal error: plain\n"})
case("session-long-strings", {"session.json": json.dumps({"state": "ended", "device": "d" * 9000, "app": {"source": "/a/B.app", "bundle_id": "€" * 3000, "version": "v" * 200}})})
case("entries-over-4096", {"stderr.log": "Unimplemented syscall (451)\n"}, fill=[{"dir": "run-001/bulk", "count": 4100, "name": "f%04d.log", "text": ""}])
case("ui-tree-bare-list", {"ui-tree.json": json.dumps([{"type": "A", "label": "one", "children": [{"type": "B"}]}, [{"type": "C"}], 5])})
case("tree-name-variants", {"tree-a.json": json.dumps({"type": "Z1"}), "mytree.json": json.dumps({"type": "Z2"}), "treeish.txt": "{}", "ax-tree.json": json.dumps({"type": "Z3"})},
     mtimes={"tree-a.json": T0, "mytree.json": T0, "ax-tree.json": T0})
