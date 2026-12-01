#!/usr/bin/env python3
"""Adds the generated cases of testdata/cases: run folders made of lines the runtime writes (and near misses of them) in a fixed
random order, so the answers of the engine are recorded for the combinations the hand-made cases do not name.

    python3 -I randcases.py CASES_DIR [COUNT]
"""
import gzip, json, random, shutil, sys
from pathlib import Path

OUT = Path(sys.argv[1])
COUNT = int(sys.argv[2]) if len(sys.argv) > 2 else 80
T0 = 1_796_000_000.0
IMAGES = ["libxpc.dylib", "libdispatch.dylib", "libsystem_kernel.dylib", "DemoApp", "UIKitCore", "AttributeGraph", "anon", "-", "dyld_sim"]
PROCS = ["DemoApp", "DisplayHost", "darlingserver", "notifyd", "lsd", "tccd", "app"]
SERVICES = ["com.apple.mobile.keybagd", "com.apple.nsurlsessiond", "com.apple.foo.service", "com.example.Bar"]
WORDS = ["mach", "xpc", "time", "sig", "oom", "loop", "frame", "thread", "process", "plan", "crash", "mach-o", "machine", "timed", "timeout",
         "libxpc", "errno", "bootstrap", "fatal", "error", "Error:", "Process", "Exception", "#3", "12", "0x10", "ENOSYS", "1102", "x1102x"]
SECRETS = ["hunter22", "tok_abcdef0123456789", "ghp_" + "a" * 24, "Bearer abcdefgh12345678"]


def hexn(r, bits=32):
    return "%x" % r.getrandbits(bits)


def line(r, step, allowed):
    t = r.choice(allowed) if r.random() < 0.9 else r.randrange(40)
    tid, pid = r.randrange(1, 9), r.randrange(100, 110)
    img, off = r.choice(IMAGES), r.randrange(0, 0x40000)
    if t == 0: return "darling: native-fault-addr tid=%d pid=%d signal=%d code=%d addr=0x%s%s" % (tid, pid, r.choice([4, 5, 6, 7, 11]), r.randrange(-1, 4), hexn(r), r.choice(["", " exe=%s" % r.choice(PROCS)]))
    if t == 1: return "darling: native-fault-symbol tid=%d what=%s addr=0x%s image=%s offset=0x%x" % (tid, r.choice(["pc", "lr", "fp"]), hexn(r), img, off)
    if t == 2: return "darling: native-fault tid=%d signal=%d code=%d pc=0x%s lr=0x%s" % (tid, r.choice([0, 4, 5, 6, 7, 11, 64]), r.randrange(-1, 4), hexn(r), hexn(r))
    if t == 3: return "darling: native-fault-frame tid=%d frame=%d fp=0x%s lr=0x%s" % (tid, r.randrange(5), hexn(r), hexn(r))
    if t == 4: return "frostline-abort pid=%d caller=%s%s" % (pid, r.choice([img + "+0x%x" % off, "0x" + hexn(r), "main"]), r.choice(["", " frames=" + ",".join(r.choice([img + "+0x%x" % off, "0x" + hexn(r), "x"]) for _ in range(r.randrange(1, 4)))]))
    if t == 5: return "darling: abort-reason kind=%s%s ns=%d code=0x%d flags=0x0 reason=%s" % (r.choice(["abort", "exit"]), r.choice(["", " pid=%d" % pid]), r.randrange(0, 24), r.randrange(9), r.choice(["", "Disconnect with invalid receive port", "uncaught exception in app"]))
    if t == 6: return "darling: exit-trace status=%d tid=%d pc=0x%s" % (r.choice([0, 1, 3, 134, 139, 200]), tid, hexn(r))
    if t == 7: return "linux-display real-child pid=%d waited=%d status=%s" % (pid, pid, r.choice(["0000", "0100", "000b", "0006", "0086", "007f", "0009"]))
    if t == 8: return "linux-display bootstrap-stage image pid=%d waited=%d status=%s killed=%d" % (pid, pid, r.choice(["0000", "0009", "000b"]), r.randrange(2))
    if t == 9: return "linux-display daemon-spawn tag=%s pid=%d" % (r.choice(PROCS), pid)
    if t == 10: return "linux-display daemon-reaped idx=%d %swaited=%d status=%s" % (r.randrange(5), r.choice(["", "tag=%s " % r.choice(PROCS)]), pid, r.choice(["0000", "0100", "000b", "0009"]))
    if t == 11: return "linux-display launched actual-child pid=%d" % pid
    if t == 12: return "linux-display fatal bootstrap-%s%s" % (r.choice(["interface-serial", "request-bound"]), r.choice(["", "=7"]))
    if t == 13: return "linux-display bootstrap-reply routine=%d service=%s error=%d rc=%d sender=%d" % (r.randrange(200, 210), r.choice(SERVICES), r.choice([0, 0, 124, 1102]), r.choice([0, 5]), pid)
    if t == 14: return r.choice(["bootstrap_look_up of %s failed with 1102", "bootstrap lookup \"%s\" not found", "xpc connection to '%s' invalid", "mach port \"%s\" failed", "lookup %s failed"]) % r.choice(SERVICES)
    if t == 15: return "Unable to bootstrap_check_in() to namedDelegatePort '%s'" % r.choice(SERVICES)
    if t == 16: return "NSCocoaErrorDomain Code=%d%s" % (r.choice([4097, 4099, 4098]), r.choice(["", " \"service named %s\"" % r.choice(SERVICES)]))
    if t == 17: return "darlingserver: mach-msg-error stage=send mr=0x%d msgh_id=%d port=0x5 pid=%d n=3" % (r.randrange(9), r.randrange(-3, 9), pid)
    if t == 18: return r.choice(["Unimplemented syscall (%d)", "Unimplemented machdep trap (%d)", "darling: unknown-syscall nr=%d n=2 caller=libx+0x1", "darling: unknown-machdep-trap nr=%d n=1 caller=libx+0x1"]) % r.choice([3, 20, 451, 530, 99999])
    if t == 19: return r.choice(["got ENOSYS", "Function not implemented here", "errno=78", "errno 38", "errno=39", "xENOSYS", "ENOSYSx"])
    if t == 20: return r.choice(["input plan p1 timed out", "plan-timeout reached", "plan timeout", "plantimeout", "plan  timeout"])
    if t == 21: return "SIG%s t=1 sender_pid=%d sender_tid=1 sender_comm=%s x target_pid=%d target_comm=%s code=%d" % (r.choice(["9", "15", "6"]), pid, r.choice(PROCS), pid + 1, r.choice(PROCS), r.choice([-2, 0, 128]))
    if t == 22: return r.choice(["ustack:", "USTACK", "kstack:", "END", "  frame_%d" % r.randrange(9), "# note", "  other"])
    if t == 23: return "* thread #%d%s%s" % (r.randrange(1, 4), r.choice(["", ", tid = 0x%x" % r.randrange(1 << 20), ", name = 'main'"]), r.choice(["", ", stop reason = EXC_BAD_ACCESS (code=1)", ", stop reason = signal SIGABRT", ", stop reason = EXC_BREAKPOINT"]))
    if t == 24: return "    frame #%d: 0x%s %s`%s + %d" % (r.randrange(6), hexn(r), r.choice(IMAGES), r.choice(["main", "-[VC crash]", "start"]), r.randrange(100))
    if t == 25: return r.choice(["Program received signal SIGABRT, Aborted.", "Program received signal SIGSEGV, Segmentation fault."])
    if t == 26: return "#%d  0x%s in %s () from /lib/%s" % (r.randrange(5), hexn(r), r.choice(["raise", "abort", "main"]), r.choice(IMAGES))
    if t == 27: return r.choice(["Process:               %s [%d]" % (r.choice(PROCS), pid), "Exception Type:        EXC_CRASH (SIGABRT)", "Exception Type:        EXC_BAD_ACCESS", "Crashed Thread:        %d" % r.randrange(4),
                                  "%d   %s   0x%s main + 4" % (r.randrange(5), r.choice(IMAGES), hexn(r))])
    if t == 28: return r.choice(["Terminating app due to uncaught exception 'NSInvalidArgumentException', reason: 'x'", "Fatal error: Index out of range", "Assertion failed: (x)", "libc++abi: terminating due to uncaught exception",
                                  "BUG IN CLIENT OF LIBDISPATCH: Invalid wlh state", "EXC_BAD_ACCESS in thread", "Disconnect with invalid receive port", "Unhandled JS Exception: boom", "RCTRedBox [error]: red"])
    if t == 29: return "frostline-limit-hit name=%s lane=canon pid=%d proc=%s value=%d limit=%d real=unbounded action=%s n=%d t_us=5" % (r.choice(["unit-pids", "unit-memory", "scene-layers", "bogus-limit"]), pid, r.choice(PROCS), r.randrange(100), r.randrange(100), r.choice(["hit", "high-water", ""]), r.randrange(1, 9))
    if t == 30: return "frostline-server-died pid=%d status=%d signal=%s generation=1 t=1.5s teardown=%s" % (pid, r.choice([-1, 0, 1, 3]), r.choice(["-", "SIGSEGV", "SIGKILL"]), r.choice(["False", "True"]))
    if t == 31: return " ".join(r.choice(WORDS) for _ in range(r.randrange(1, 6)))
    if t == 32: return "Fatal error: %s" % r.choice(SECRETS)
    if t == 33: return "Unimplemented syscall (451) " + r.choice(SECRETS) + " tail"
    if t == 34: return "darling: native-fault tid=%d signal=11 code=1 pc=0x%s lr=0x%s mono_us=%d" % (tid, hexn(r), hexn(r), r.randrange(1 << 30))
    if t == 35: return "noise %d %s" % (step, "x" * r.randrange(60))
    if t == 36: return "x" * r.randrange(8100, 8300)
    if t == 37: return ("Unimplemented syscall (451) " + "é" * r.randrange(10)) if r.random() < 0.5 else "Fatal error: ünïcode   sp ace"
    if t == 38: return "darling: native-fault-symbol tid=%d what=pc addr=0x%s image=%s offset=0x%x path=/x/y" % (tid, hexn(r), r.choice(IMAGES), off)
    return "plain line %d" % step


def case(i):
    r = random.Random(1000 + i)
    name = "rand-%03d" % i
    d = OUT / name
    if d.exists():
        shutil.rmtree(d)
    run = d / "state" / "run-001"
    run.mkdir(parents=True)
    files, mtimes = {}, {}
    nlines = r.choice([3, 10, 30, 80])
    allowed = r.sample(range(40), r.randrange(2, 9))
    eol = r.choice(["\n", "\n", "\r\n"])
    for f in r.sample(["stderr.log", "server.log", "stdout.log", "sigtrace.txt", "a.lldb", "b.gdb", "c.crash", "run-sh.log", "x.stacks"], r.randrange(1, 4)):
        files[f] = eol.join(line(r, k, allowed) for k in range(r.randrange(2, nlines))) + eol
    if r.random() < 0.5:
        files["maps.txt"] = "".join("%x-%x r-xp %08x 00:00 0 /usr/lib/%s\n" % (a, a + 0x100000, 0, r.choice(IMAGES)) for a in range(0x180000000, 0x180000000 + 0x100000 * r.randrange(1, 6), 0x100000))
    if r.random() < 0.4:
        files["symbols.json"] = json.dumps({r.choice(IMAGES): {"0x%x" % r.randrange(0, 0x40000): "sym_%d" % k for k in range(4)}})
    sess = {"state": r.choice(["ready", "ended", "failed", "running"])}
    for k, v in [("reason", r.choice(["timed out", "no first ui", "stall", "disk"])), ("ui", r.choice([True, False])), ("runsh_exit", r.choice([0, 2, None])),
                 ("app_exit", r.choice([{"pid": 5, "exit_signal": "SIGSEGV"}, {"pid": 6, "exit_status": 3}, {"pid": 7, "exit_status": 0}, None])),
                 ("app", {"source": "/x/Demo.app", "bundle_id": "com.e.demo", "version": "1.0"}), ("device", "d%d" % r.randrange(3))]:
        if r.random() < 0.5 and v is not None:
            sess[k] = v
    if r.random() < 0.7:
        files["session.json"] = json.dumps(sess)
    if r.random() < 0.3:
        files["timeline.jsonl"] = "\n".join(json.dumps(x) for x in [{"event": "start"}] + ([{"event": "first-ui"}] if r.random() < 0.4 else []) + [{"event": "end", "reason": r.choice(["timeout", "stall", "user", ""])}]) + "\n"
    if r.random() < 0.25:
        files["agent-calls.jsonl"] = json.dumps({"argv": [r.choice(["tap", "look", "ui-tree"])], "result": r.choice([{"ok": False, "error": "timeout", "message": "t"}, {"nodes": [{"type": "Button", "label": "Go"}]}, {"ok": True}])}) + "\n"
    if r.random() < 0.3:
        files["ui-tree.json"] = json.dumps({"nodes": [{"type": r.choice(["Button", "Alert", "Sheet", "Text"]), "label": "L%d" % k, "secure": r.random() < 0.3, "value": "hunter22", "focused": r.random() < 0.2, "frame": [0, 0, 10, 10]} for k in range(r.randrange(1, 8))]})
        mtimes["ui-tree.json"] = T0 + r.randrange(100)
    for k in range(r.randrange(0, 5)):
        files["f%d.png" % k] = b"PNG%d" % k
        mtimes["f%d.png" % k] = T0 + r.randrange(100)
    if r.random() < 0.15:
        files["c.ips"] = json.dumps({"procName": "Demo", "pid": 9, "faultingThread": 0, "exception": {"type": "EXC_CRASH", "signal": r.choice(["SIGABRT", "SIGSEGV"])}, "usedImages": [{"name": "Demo", "base": 4096}],
                                    "threads": [{"id": 1, "frames": [{"imageIndex": 0, "imageOffset": r.randrange(100), "symbol": r.choice(["main", None])}]}]})
    secrets = [r.choice(SECRETS)] if r.random() < 0.3 else []
    for rel, data in files.items():
        p = run / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        data = data.encode() if isinstance(data, str) else data
        if len(data) > 32768:
            p = p.with_name(p.name + ".fixture.gz")
            data = gzip.compress(data, 9, mtime=0)
        p.write_bytes(data)
    desc = {"name": name, "run": "run-001", "via": "analyze", "analysis_seconds": 1.5, "human": True, "symlinks": [], "hardlinks": [], "subst": [], "modes": {},
            "mtimes": {"run-001/" + k: v for k, v in mtimes.items()}, "args": {"secrets": secrets} if secrets else {}}
    (d / "case.json").write_text(json.dumps(desc, indent=1, sort_keys=True))


for i in range(COUNT):
    case(i)
