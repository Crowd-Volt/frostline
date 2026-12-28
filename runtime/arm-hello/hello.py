#!/usr/bin/env python3
"""Run the arm-hello pthread fixture on Linux ARM: Darling's mldr and host dyld hand over to Apple's
dyld_sim, which loads the pinned iOS 26.5 runtime closure. Unprivileged throughout.

    python3 -I hello.py run --build-label L --host-profile {default,experimental-darwin23}
                            --tpidrro-emulation {off,experimental-tpidrro-fault-emulation} --native-build DIR

DIR is the native-build folder, the compiler lane's root: hello.lock.json "compiler" names the clang, ld
and SDK under it.

The host profile is the Darwin identity Darling reports (hello.lock.json host_profiles); the machine
is Linux, and the result records it. default answers kern.osrelease with 20.6.0, which the runtime's
minimum-host check refuses. experimental-darwin23 is opt-in: it answers 23.0.0 and implements
nothing of Darwin 23, so a run under it is never more than a run under that advertisement.

The TPIDRRO emulation (hello.lock.json host_experimental.tpidrro_emulation) is a separate opt-in
experiment. Linux keeps TPIDRRO_EL0 at 0, where XNU keeps the thread's TSD base. In this mode
Darling's SIGSEGV handler emulates that register at three pinned load sites in dyld_sim and libdyld
and declines every other fault. mldr authenticates the two pinned files and binds each site to its
image's live mapping before the mode is on (prebinding). The handler then accepts only those
addresses, while the kernel reports the bound mapping there and the pinned words are still there,
and only with the TSD base of the Darwin thread mldr established for the faulting native thread. A
fault at a bound address that finds the mapping or the words changed revokes that image's binding
for the rest of the process. What the kernel's mapping query cannot show, the genuine file mapped
again over exactly the bound range between two such lookups, is not told apart; the native probe
records it as a limit (hello.lock.json binding_limits). With it on, the run adds a TLS
fixture (two threads reading one __thread variable through __tlv_get_addr), executions without the
emulation, fault controls the emulation must decline, and a native probe of the emulation's
decisions; the result records its hit and decline counts and the time spent in its checks. Every
execution's environment also names the runtime root in IPHONE_SIMULATOR_ROOT (hello.lock.json
launch_environment).

One invocation writes one new directory, <private>/exec/<UTC>-<hex>/. Before anything executes it
refuses unless:
  * this checkout is clean and the arm-bootstrap and native-build helpers it reuses are the pinned files;
  * build L is a complete hello_build.py build: every core target exited 0, the patches recorded for
    it are exactly hello.lock.json's, and its artifacts still hash as inspected;
  * build L's host libraries export every name hello.lock.json's host_abi lists, and its source
    still sets the default release the lock records;
  * the runtime closure re-verifies against its pinned receipt (arm-inputs verify_extract.py verify)
    and the manifest used for binding is the receipt's;
  * the compiler lane's trees hash as native-build/inputs.lock.json pins them.
It then compiles and links the fixture fresh (the worker returns 42) and a mutant (the worker returns
43) and checks both are arm64 iOS-simulator executables.

Every execution gets its own directory: a fresh prefix holding only the host dyld and the three host
libraries from build L plus one fixture, its own darlingserver --unprivileged-prefix, a fresh nonce,
a deadline and the lab CPU and memory limits. Observed executions stop twice on stdin: while the
worker thread runs (the Linux task list), and after main printed its marker and dyld's loaded-image
list (/proc/<pid>/maps). Each mapped runtime file is hashed and bound to the receipt manifest, each
mapped prefix file to build L or the fixture, and each image dyld reports to a file by path, LC_UUID
and a mapping at its header address.

Executions under the chosen profile: two acceptance runs, the mutant, and controls that must fail
without a marker: no DYLD_ROOT_PATH, a prefix without libsystem_pthread.dylib, and the fixture
relabelled as macOS. Under the default profile, whatever was chosen: the fixture must die by
SIGTRAP, and a second execution under gdb must stop at the runtime's own minimum-host trap (pinned
file, offset and instruction, with the major it parsed in x0). An unknown profile name must be
refused by mldr. An execution that calls one of the fail-closed host exports fails. The exit status
is 0 only when every check holds; result.json says which did not.

With the TPIDRRO emulation on, every execution above runs with it, and these are added:
  * every emulated execution must show mldr prebinding both pinned images (their files under the
    runtime root, with the pinned hashes) and all three sites at the pinned offsets, and every hit
    at a prebound site, with the TSD base of the Darwin thread established for that native thread;
    observed executions bind the prebound mappings to /proc/<pid>/maps and the files' hashes, and
    the main thread's Darwin thread to host dyld's _main_thread symbol;
  * the TLS fixture, observed while both threads are alive after all their __tlv_get_addr calls,
    must exit 0 with distinct, stable per-thread addresses holding each thread's own value, every
    TLV hit at libdyld's prebound site (the receipt's file, mapped where dyld reports libdyld with
    its pinned UUID), on exactly the two Linux threads, each with its own TSD base and the Darwin
    thread its own pthread_self names;
  * without the emulation the fixture must die by SIGSEGV, and under gdb stop at the pinned dyld_sim
    load with x8 = 0 and fault address 0x18; mldr must refuse an unknown mode name;
  * fault controls (fixtures/fault.c), each after an emulated __tlv_get_addr on main (and on the
    worker for the thread modes), must be declined for the expected reason and kill the process by
    SIGSEGV: a NULL load; the fixture's own copy of the pinned words; dyld_sim's bytes as an
    anonymous copy, a file copy, a second mapping of the genuine file and a writable mapping of it;
    a NULL TSD base, a zeroed page, a page of nonzero slots, a copy of the thread's own TSD and the
    main thread's live base; libdyld's bound page made writable, and replaced by an anonymous copy;
  * the native probe (probe/tpidrro_probe.c, compiled for Linux from build L's patched sources)
    must report every check this harness expects, in order, each holding: prebinding refusals;
    bound-mapping lifecycle cases, each with its own binding, that must end refused for good once
    a change is seen (the whole mapping removed and the genuine file mapped back, seen by a lookup,
    by a fault and from another thread; a page replaced; protection, words and writability
    changed and restored); positive emulations, the reviewers' counterexamples and the other
    refusals. It must also record the limit as stated (PROBE_LIMITS), and the runtime files must
    hash as pinned afterwards.
Without IPHONE_SIMULATOR_ROOT the process must die where this Darling diverges from XNU
(access(NULL) faults instead of failing with EFAULT).
"""
import argparse
import hashlib
import importlib.util
import json
import lzma
import os
import queue
import re
import secrets
import shutil
import signal
import stat
import struct
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
BOOTSTRAP = os.path.join(REPO, "runtime", "arm-bootstrap")
NATIVE = os.path.join(REPO, "runtime", "compiler-inputs")
sys.path[:0] = [BOOTSTRAP, HERE]   # macho; native_root beside this file
import macho  # noqa: E402  arm-bootstrap's Mach-O reader
from native_root import CONFIG, NATIVE_BUILD, native_root  # noqa: E402,F401  the compiler lane's root (one resolver)

with open(os.path.join(HERE, "hello.lock.json")) as f:
    LOCK = json.load(f)
# the lab folders the lock names live in the running account's ~/work/ios-linux-lab (<LAB_WORK>): the lock names no home
for _where, _key in ((LOCK, "private"), (LOCK["bootstrap"], "private"), (LOCK["runtime"], "transfer"), (LOCK["runtime"], "extract")):
    _where[_key] = _where[_key].replace("<LAB_WORK>", os.path.expanduser("~/work/ios-linux-lab"), 1)
with open(os.path.join(BOOTSTRAP, "inputs.lock.json")) as f:
    CORE = json.load(f)
SITE_NAMES = [s["name"] for s in LOCK["host_experimental"]["tpidrro_emulation"]["sites"]]

SYSTEM_ROOT = "/Volumes/SystemRoot"  # Darling's vchroot exit path to the Linux root
SOCKET = ".darlingserver.sock"
SUN_PATH_MAX = 107
HOST_FILES = {
    "usr/lib/dyld": "src/external/dyld/dyld",
    "usr/lib/system/libsystem_kernel.dylib": "src/external/xnu/darling/src/libsystem_kernel/libsystem_kernel.dylib",
    "usr/lib/system/libsystem_platform.dylib": "src/external/libplatform/libsystem_platform.dylib",
    "usr/lib/system/libsystem_pthread.dylib": "src/external/libpthread/src/libsystem_pthread.dylib",
}
MLDR = "src/startup/mldr/mldr"
SERVER = "src/external/darlingserver/darlingserver"
STREAM_CAP = 1 << 20  # bytes kept per stdout/stderr stream; the rest is counted, not stored
MARKER = re.compile(r"^arm-hello nonce=(\S*) worker=(-?\d+) other_thread=(\d) main_tid=(\d+) worker_tid=(\d+) "
                    r"osrelease=(\S+)$")
IMAGE = re.compile(r"^arm-hello-image (\d+) ([0-9a-f]{32}|none) 0x([0-9a-f]+) 0x([0-9a-f]+) (.*)$")
TLS_MARKER = re.compile(r"^arm-hello-tls nonce=(\S*) main_tid=(\d+) worker_tid=(\d+) main_self=0x([0-9a-f]+) "
                        r"worker_self=0x([0-9a-f]+) main_addr=0x([0-9a-f]+) worker_addr=0x([0-9a-f]+) "
                        r"main_value=0x([0-9a-f]{16}) worker_value=0x([0-9a-f]{16}) main_stable=(\d) worker_stable=(\d) "
                        r"rereads=(\d+)$")
FAULT_MARKER = re.compile(r"^arm-hello-fault nonce=\S* mode=\S+ survived$")
FAULT_SETUP = re.compile(r"^arm-hello-fault-setup nonce=(\S*) mode=(\S+) tid=(\d+) (base|page)=0x([0-9a-f]+)$")
PROFILE_VARIABLE = "__mldr_host_profile"
PROFILES = ("default", "experimental-darwin23")
EMULATION_VARIABLE = "__mldr_tpidrro_emulation"
EMULATION = "experimental-tpidrro-fault-emulation"
EMULATION_MODES = ("off", EMULATION)
HEX = r"0x([0-9a-fA-F]+)"
EMU_HIT = re.compile(r"^darling: tpidrro-emulation hit site=(\S+) tid=(\d+) thread=%s tsd=%s pc=%s addr=%s image=%s$"
                     % (HEX, HEX, HEX, HEX, HEX), re.M)
EMU_DECLINED = re.compile(r"^darling: tpidrro-emulation declined reason=(\S+) signal=(\d+) code=(-?\d+) pc=%s addr=%s$"
                          % (HEX, HEX), re.M)
EMU_SUMMARY = re.compile(r"^darling: tpidrro-emulation summary status=(-?\d+) hits=(\d+) (\S+)=(\d+) (\S+)=(\d+) "
                         r"(\S+)=(\d+) threads=(\d+) untracked=(\d+) declined=(\d+) emulate_ticks=(\d+) cntfrq=(\d+)$", re.M)
EMU_THREAD = re.compile(r"^darling: tpidrro-emulation thread tid=(\d+) thread=%s tsd=%s (\S+)=(\d+) (\S+)=(\d+) "
                        r"(\S+)=(\d+)$" % (HEX, HEX), re.M)
EMU_DECLINES = re.compile(r"^darling: tpidrro-emulation declines reason=(\S+) count=(\d+)$", re.M)
EMU_PREBOUND_IMAGE = re.compile(r"^darling: tpidrro-emulation prebound image=(\S+) path=(\S+) sha256=([0-9a-f]{64}) "
                                r"dev=(\d+):(\d+) inode=(\d+) base=0x([0-9a-f]+) vma=0x([0-9a-f]+)-0x([0-9a-f]+) "
                                r"offset=0x0 perms=r-xp$", re.M)
EMU_PREBOUND_SITE = re.compile(r"^darling: tpidrro-emulation prebound site=(\d+) image=(\S+) pc=0x([0-9a-f]+)$", re.M)
EMU_NOT_PREBOUND = re.compile(r"^darling: tpidrro-emulation not prebound(?: image=(\S+) reason=(\S+)|: (.*))$", re.M)
EMU_PREBOUND_COUNT = re.compile(r"; (\d+) of them prebound to authenticated runtime mappings;")
PROBE_CHECK = re.compile(r"^probe-check name=(\S+) want=(\S*) got=(\S*) ok=([01])(?: (.*))?$")
PROBE_SUMMARY = re.compile(r"^probe-summary checks=(\d+) failures=(\d+)$")
PROBE_LIMIT = re.compile(r"^probe-limit name=(\S+) observed=(\S*)(?: (.*))?$")
UNIMPLEMENTED = re.compile(r"(\w+) is not implemented by this Darling host libsystem_kernel")
GDB_COMMANDS = """set pagination off
set confirm off
set startup-with-shell off
handle all nostop noprint pass
handle SIGTRAP stop print nopass
handle SIGSEGV stop print nopass
handle SIGBUS stop print nopass
handle SIGILL stop print nopass
handle SIGABRT stop print nopass
run
info registers pc x0 x8
info proc mappings
p/x $_siginfo._sifields._sigfault.si_addr
kill
"""


class Refused(Exception):
    """An input is not the pinned one, or an output cannot be trusted; nothing more runs."""


def utc_now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def limits():
    """CPU 2-3, a 12 GiB address-space limit and nice 10. Each tool execs the next, so the
    process started with these keeps the PID of the final program."""
    lim = LOCK["limits"]
    return [shutil.which("taskset"), "-c", lim["cpus"], shutil.which("prlimit"),
            "--as=%d" % lim["address_space_bytes"], "--", shutil.which("nice"), "-n", str(lim["nice"])]


# ---- inputs -------------------------------------------------------------------------------------
def tool_identity():
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=REPO, stdout=subprocess.PIPE, check=True).stdout.decode().strip()
    dirty = subprocess.run(["git", "status", "--porcelain"], cwd=REPO, stdout=subprocess.PIPE, check=True).stdout.decode()
    if dirty.strip():
        raise Refused("checkout %s is not clean:\n%s" % (REPO, dirty))
    return {"commit": head, "checkout": REPO}


def check_reused_files():
    """arm-bootstrap (core_build, macho) and native-build (frozen) files read by this component."""
    found = {}
    for group, root in (("bootstrap", BOOTSTRAP), ("native_build", NATIVE)):
        for name, want in sorted(LOCK[group]["files"].items()):
            got = sha256_file(os.path.join(root, name))
            if got != want:
                raise Refused("%s/%s is %s, hello.lock.json pins %s" % (os.path.basename(root), name, got, want))
            found["%s/%s" % (os.path.basename(root), name)] = got
    return found


def read_json(path):
    with open(path) as f:
        return json.load(f)


def verify_build(private, label):
    """A complete hello_build.py build of this lock's patch set whose artifacts are unchanged."""
    runs, build = os.path.join(private, "runs", label), os.path.join(private, "build", label)
    source = read_json(os.path.join(runs, "source.json"))
    pin = CORE["darling"]
    if (source.get("commit"), source.get("tree")) != (pin["commit"], pin["tree"]):
        raise Refused("build %s is not from the pinned fork" % label)
    want_core = [(p["file"], p["sha256"]) for p in CORE["patches"]]
    if [(p["file"], p["sha256"]) for p in source.get("patches_applied", [])] != want_core:
        raise Refused("build %s does not carry arm-bootstrap's build patches" % label)
    hello = read_json(os.path.join(runs, "hello-patches.json"))
    want = [(p["file"], p["sha256"], p["repo"]) for p in LOCK["patches"]]
    got = [(p["file"], p["sha256"], p["repo"]) for p in hello.get("applied_after_core_build_source", [])]
    if got != want:
        raise Refused("build %s carries patches %s, hello.lock.json pins %s" % (label, got, want))
    configure = read_json(os.path.join(runs, "configure.json"))
    if configure["result"]["exit"] != 0:
        raise Refused("build %s configure exited %s" % (label, configure["result"]["exit"]))
    built = read_json(os.path.join(runs, "build.json"))
    exits = {t["target"]: t["exit"] for t in built["targets"]}
    if exits != {t: 0 for t in CORE["core_targets"]}:
        raise Refused("build %s targets: %s" % (label, exits))
    inspects = sorted(n for n in os.listdir(runs) if n.startswith("inspect-") and n.endswith(".json"))
    if not inspects:
        raise Refused("build %s was never inspected" % label)
    recorded = {}
    for name in inspects:
        for a in read_json(os.path.join(runs, name))["artifacts"]:
            recorded.setdefault(os.path.relpath(a["path"], build), set()).add(a["sha256"])
    artifacts = {}
    for rel in CORE["core_artifacts"]:
        path = os.path.join(build, rel)
        got = sha256_file(path)
        if recorded.get(rel) != {got}:
            raise Refused("build %s artifact %s is %s, inspected as %s" % (label, rel, got, sorted(recorded.get(rel, []))))
        artifacts[rel] = {"path": path, "sha256": got}
    return {"label": label, "build_tree": build, "artifacts": artifacts,
            "records": {n: sha256_file(os.path.join(runs, n)) for n in
                        ["source.json", "hello-patches.json", "configure.json", "build.json"] + inspects},
            "source_commit": source["commit"], "source_tree": source["tree"], "source_dir": source["source_tree"],
            "patches": [{"file": "arm-bootstrap/" + p["file"], "sha256": p["sha256"]} for p in source["patches_applied"]]
            + [{"file": p["file"], "sha256": p["sha256"], "repo": p["repo"]} for p in LOCK["patches"]]}


def default_release(build):
    """The release build L answers without a profile: EMULATED_RELEASE as its source sets it, which
    must be the one hello.lock.json records."""
    path = os.path.join(build["source_dir"], "src/external/xnu/darling/src/libsystem_kernel/emulation/CMakeLists.txt")
    with open(path) as f:
        found = re.findall(r'-DEMULATED_RELEASE="([^"]*)"', f.read())
    want = LOCK["host_profiles"]["default"]["kern_osrelease"]
    if found != [want]:
        raise Refused("build %s sets EMULATED_RELEASE %s, hello.lock.json records %s" % (build["label"], found, want))
    return {"kern_osrelease": want, "source": path, "source_sha256": sha256_file(path)}


def verify_host_abi(build):
    """hello.lock.json's host_abi against build L's export tries: each implemented export and each
    fail-closed name must be exported by the library the inventory names. Exporting a name says
    nothing about implementing it; the inventory keeps the two apart."""
    exports, missing = {}, []

    def exported(lib, name):
        if lib not in exports:
            with open(build["artifacts"][HOST_FILES[lib]]["path"], "rb") as f:
                img, _ = macho.arm64_image(f.read())
            exports[lib] = set(img.exports()) if img is not None else set()
        return name in exports[lib]

    abi = LOCK["host_abi"]
    implemented = []
    for entry in abi["implemented"]:
        rec = dict(entry)
        if "export" in entry:
            rec["exported"] = exported(entry["library"], entry["export"])
            if not rec["exported"]:
                missing.append("%s %s" % (entry["library"], entry["export"]))
        implemented.append(rec)
    closed = abi["fail_closed"]
    for name in closed["names"]:
        if not exported(closed["library"], "_" + name):
            missing.append("%s _%s" % (closed["library"], name))
    if missing:
        raise Refused("build %s does not export what host_abi lists: %s" % (build["label"], ", ".join(missing)))
    still = ["%s %s" % (e["library"], e["export"]) for e in abi["removed"] if exported(e["library"], e["export"])]
    if still:
        raise Refused("build %s still exports what host_abi lists as removed: %s" % (build["label"], ", ".join(still)))
    return {"statement": abi["statement"], "implemented": implemented,
            "fail_closed": dict(closed, exported=len(closed["names"]), implemented=0),
            "advertised_only": abi["advertised_only"], "experimental_emulated": abi["experimental_emulated"],
            "removed": [dict(e, exported=False) for e in abi["removed"]], "not_changed": abi["not_changed"]}


def linux_host():
    """The machine every execution actually runs on."""
    u = os.uname()
    with open("/proc/version") as f:
        proc_version = f.read().strip()
    return {"sysname": u.sysname, "release": u.release, "version": u.version, "machine": u.machine,
            "proc_version": proc_version}


def gdb_identity():
    path = shutil.which("gdb")
    if path is None:
        raise Refused("gdb is needed to locate the default profile's trap")
    real = os.path.realpath(path)
    res = subprocess.run([real, "--version"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    return {"path": real, "sha256": sha256_file(real), "version": res.stdout.decode("utf-8", "replace").splitlines()[0]}


def load_manifest(transfer, receipt):
    """path -> entry from the receipt's manifest, checked against both of the receipt's hashes."""
    xz_path = os.path.join(transfer, receipt["manifest"]["xz_name"])
    if sha256_file(xz_path) != receipt["manifest"]["xz_sha256"]:
        raise Refused("manifest archive does not match the receipt")
    with open(xz_path, "rb") as f:
        raw = lzma.decompress(f.read())
    if hashlib.sha256(raw).hexdigest() != receipt["manifest"]["sha256"]:
        raise Refused("manifest does not match the receipt")
    entries = {}
    for line in raw.decode().splitlines():
        e = json.loads(line)
        if "path" in e:
            entries[e["path"]] = e
    return entries


def verify_runtime(run):
    rt = LOCK["runtime"]
    receipt_path = os.path.join(rt["transfer"], "receipt.json")
    if sha256_file(receipt_path) != rt["receipt_sha256"]:
        raise Refused("subset receipt does not match its pin")
    extraction = read_json(os.path.join(rt["extract"], "extraction.json"))
    tree = os.path.join(rt["extract"], "simruntime")
    if not (extraction.get("pass") is True and extraction.get("receipt_pinned") is True
            and extraction.get("receipt_sha256") == rt["receipt_sha256"] and extraction.get("tree") == tree):
        raise Refused("extraction record is not a passing, pinned extraction of %s" % tree)
    out = os.path.join(run, "runtime-verify.json")
    cmd = limits() + [sys.executable, "-I", os.path.join(REPO, "runtime", "arm-inputs", "verify_extract.py"), "verify",
                      "--transfer", rt["transfer"], "--tree", tree, "--out", out, "--receipt-sha256", rt["receipt_sha256"]]
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    verdict = read_json(out) if os.path.exists(out) else {}
    if res.returncode != 0 or verdict.get("pass") is not True:
        raise Refused("runtime closure failed re-verification (exit %d)" % res.returncode)
    receipt = read_json(receipt_path)
    return {"receipt_sha256": rt["receipt_sha256"], "manifest_sha256": receipt["manifest"]["sha256"],
            "tree": tree, "runtime_root": os.path.join(tree, rt["runtime_root"]),
            "verify": {"argv": cmd, "exit": res.returncode, "out": out, "out_sha256": sha256_file(out)},
            "manifest": load_manifest(rt["transfer"], receipt)}


def verify_lane(native):
    """The native-build compiler lane under NATIVE (the caller's native-build folder), by the tree digests its lock pins."""
    lane = LOCK["compiler"]
    lock = read_json(os.path.join(NATIVE, "inputs.lock.json"))
    setup = load_module("native_build_setup", os.path.join(NATIVE, "setup-linux.py"))
    trees = {}
    for key, rel in lane["trees"].items():
        got = setup.tree_digest(os.path.join(native, rel))
        if got["sha256"] != lock[key]:
            raise Refused("compiler lane %s is %s, native-build pins %s" % (rel, got["sha256"], lock[key]))
        trees[key] = dict(got, path=rel)
    versions = {}
    for name, argv in (("clang", [lane_path(native, "clang"), "--version"]), ("ld64", [lane_path(native, "ld"), "-v"])):
        res = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        versions[name] = res.stdout.decode("utf-8", "replace").splitlines()[:2]
    return {"trees": trees, "versions": versions, "target": lane["target"]}


def lane_path(native, key):
    """hello.lock.json's compiler KEY (clang, ld, sdk) under NATIVE, the native-build folder the caller names"""
    return os.path.join(native, LOCK["compiler"][key])


# ---- fixtures -----------------------------------------------------------------------------------
def run_logged(argv, log):
    with open(log, "xb") as f:
        f.write(("$ %s\n" % " ".join(argv)).encode())
        f.flush()
        return subprocess.run(argv, stdout=f, stderr=subprocess.STDOUT).returncode


def describe_fixture(path):
    with open(path, "rb") as f:
        data = f.read()
    img, slices = macho.arm64_image(data)
    if img is None:
        raise Refused("%s has no arm64 slice" % path)
    s = img.summary()
    return {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data), "slices": slices, "uuid": img.uuid,
            "build": img.build, "filetype": s["filetype"], "cpusubtype": img.cpusubtype,
            "dylinker": img.dylinker, "dylibs": [d["path"] for d in img.dylibs]}


def require_runnable(info):
    """What this harness accepts as the program to execute: an arm64 iOS-simulator executable."""
    build = info.get("build") or {}
    problems = []
    if info.get("filetype") != "execute":
        problems.append("filetype %s" % info.get("filetype"))
    if info.get("cpusubtype") != 0:
        problems.append("cpusubtype %s" % info.get("cpusubtype"))
    if build.get("platform_id") != 7:
        problems.append("platform %s" % build.get("platform_id"))
    if problems:
        raise Refused("not an arm64 iOS-simulator executable: %s" % ", ".join(problems))
    return info


def disassemble(path):
    """Every instruction in the linked binary's code, as llvm-objdump prints it (first line, the
    file name, dropped)."""
    objdump = os.path.join(CORE_TOOLCHAIN, "usr", "bin", "llvm-objdump")
    res = subprocess.run([objdump, "--macho", "-d", "--no-show-raw-insn", path],
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    return {"exit": res.returncode, "lines": res.stdout.decode("utf-8", "replace").splitlines()[1:]}


def code_difference(a, b):
    """The instruction lines that differ between two disassemblies with the same layout, or None
    when the layouts differ."""
    if len(a) != len(b):
        return None
    return [[x, y] for x, y in zip(a, b) if x != y]


def function_of(lines, index):
    """The label ('_worker' for '_worker:') of the function the instruction at lines[index] is in."""
    for line in reversed(lines[:index + 1]):
        if line.endswith(":") and not line[:1].isdigit():
            return line[:-1]
    return None


def mutation_only_in_worker_result(base_lines, mutant_lines):
    """The mutant differs from the baseline only where _worker produces its result: every differing
    instruction is the same instruction at the same address with #0x2a (42) replaced by #0x2b (43),
    and every one is in _worker (clang may emit the constant on more than one return path).
    main's own comparison with 42 stays the same."""
    if len(base_lines) != len(mutant_lines):
        return False
    changed = [i for i, (x, y) in enumerate(zip(base_lines, mutant_lines)) if x != y]
    return bool(changed) and all(
        "#0x2a" in base_lines[i] and mutant_lines[i] == base_lines[i].replace("#0x2a", "#0x2b")
        and function_of(base_lines, i) == "_worker" for i in changed)


def build_fixture(native, run, name, worker_result, source="hello.c"):
    lane = LOCK["compiler"]
    src = os.path.join(HERE, "fixtures", source)
    obj, out = os.path.join(run, name + ".o"), os.path.join(run, name)
    defines = [] if worker_result is None else ["-DHELLO_WORKER_RESULT=%d" % worker_result]
    compile_argv = limits() + [lane_path(native, "clang"), "-target", lane["target"], "-isysroot", lane_path(native, "sdk"), "-O2"] + \
        defines + ["-c", src, "-o", obj]
    link_argv = limits() + [lane_path(native, "ld"), "-arch", "arm64", "-platform_version", "ios-simulator",
                            lane["deployment_target"], lane["sdk_version"], "-syslibroot", lane_path(native, "sdk"),
                            "-undefined", "error", "-twolevel_namespace", obj, "-o", out, "-lSystem"]
    steps = []
    for step, argv in (("compile", compile_argv), ("link", link_argv)):
        rc = run_logged(argv, os.path.join(run, "%s-%s.log" % (name, step)))
        steps.append({"step": step, "argv": argv, "exit": rc})
        if rc:
            raise Refused("fixture %s %s exited %d" % (name, step, rc))
    info = require_runnable(describe_fixture(out))
    return {"name": name, "source": src, "source_sha256": sha256_file(src), "defines": defines, "steps": steps,
            "object_sha256": sha256_file(obj), "path": out, "info": info, "code": disassemble(out)}


def relabel_platform(src, dst, platform):
    """Copy of src with LC_BUILD_VERSION's platform field replaced: a control input only."""
    with open(src, "rb") as f:
        data = bytearray(f.read())
    ncmds, sizeofcmds = struct.unpack_from("<II", data, 16)
    p = 32
    for _ in range(ncmds):
        cmd, size = struct.unpack_from("<II", data, p)
        if cmd == 0x32:
            struct.pack_into("<I", data, p + 8, platform)
            with open(dst, "xb") as f:
                f.write(data)
            os.chmod(dst, 0o755)
            return
        p += size
    raise Refused("no LC_BUILD_VERSION in %s" % src)


# ---- one execution ------------------------------------------------------------------------------
def make_prefix(exec_dir, build, fixture_path, omit=()):
    prefix = os.path.join(exec_dir, "p")
    if len(os.path.join(prefix, SOCKET)) > SUN_PATH_MAX:
        raise Refused("socket path too long for AF_UNIX: %s" % prefix)
    files = {}
    for rel, artifact in HOST_FILES.items():
        if rel in omit:
            continue
        dst = os.path.join(prefix, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copyfile(build["artifacts"][artifact]["path"], dst)
        files[rel] = sha256_file(dst)
        if files[rel] != build["artifacts"][artifact]["sha256"]:
            raise Refused("prefix copy of %s does not match build %s" % (rel, build["label"]))
    os.makedirs(os.path.join(prefix, "bin"))
    if fixture_path is not None:   # None: a caller that starts its program where it lies
        shutil.copyfile(fixture_path, os.path.join(prefix, "bin", "hello"))
        os.chmod(os.path.join(prefix, "bin", "hello"), 0o755)
        files["bin/hello"] = sha256_file(os.path.join(prefix, "bin", "hello"))
    return prefix, files


class Drain(threading.Thread):
    """Reads one stream to EOF: keeps the first STREAM_CAP bytes in a file, counts the rest, and
    hands complete lines to a queue when asked to."""

    def __init__(self, stream, path, lines=None):
        super().__init__(daemon=True)
        self.stream, self.path, self.lines, self.total = stream, path, lines, 0

    def run(self):
        with open(self.path, "xb") as out:
            for line in iter(self.stream.readline, b""):
                if self.total < STREAM_CAP:
                    out.write(line[:STREAM_CAP - self.total])
                self.total += len(line)
                if self.lines is not None:
                    self.lines.put(line.rstrip(b"\n"))
        if self.lines is not None:
            self.lines.put(None)


class Server:
    """darlingserver --unprivileged-prefix for one prefix, stopped when the execution is over."""

    def __init__(self, exec_dir, build, prefix):
        self.exec_dir, self.prefix = exec_dir, prefix
        self.argv = limits() + [build["artifacts"][SERVER]["path"], "--unprivileged-prefix", prefix]

    def __enter__(self):
        d = os.open(self.exec_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:   # a new file by the folder fd: a link or FIFO at the name, or a linked exec_dir, is refused, never written through
            self.log = os.fdopen(os.open("server.log", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o666,
                                         dir_fd=d), "wb")
        finally:
            os.close(d)
        self.proc = subprocess.Popen(self.argv, stdin=subprocess.DEVNULL, stdout=self.log, stderr=subprocess.STDOUT,
                                     start_new_session=True)
        deadline = time.monotonic() + 15
        while not os.path.exists(os.path.join(self.prefix, SOCKET)):
            if self.proc.poll() is not None or time.monotonic() > deadline:
                self.stop()
                raise Refused("darlingserver did not create its socket (exit %s)" % self.proc.returncode)
            time.sleep(0.002)   # it is there after 5 ms
        return self

    def stop(self):
        if self.proc.poll() is None:
            os.killpg(self.proc.pid, signal.SIGTERM)
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(self.proc.pid, signal.SIGKILL)
                self.proc.wait()
        self.log.close()
        return self.proc.returncode

    def __exit__(self, *exc):
        # lab 3 v137 (main lab run 4743: a silent darlingserver death 0.5 s after the app child): a server that had already
        # exited when the execution ended died on its own; keep its wait status and the last lines of server.log and of the
        # prefix's dserver.log (which no record kept) so the record shows why.
        died = self.proc.poll()
        self.record = {"argv": self.argv, "pid": self.proc.pid, "status_after_stop": self.stop(),
                       "log": os.path.join(self.exec_dir, "server.log"), "died_before_stop": died is not None}
        if died is not None:
            self.record["exit_status"] = died
            if died < 0:
                try:
                    self.record["exit_signal"] = signal.Signals(-died).name
                except ValueError:
                    self.record["exit_signal"] = str(-died)
            self.record["log_tail"] = _tail_lines(self.exec_dir, "server.log")
            self.record["dserver_log_tail"] = _tail_lines(self.prefix, "private/var/log/dserver.log")
            sys.stderr.write("frostline-server-died pid=%d status=%s signal=%s\n" % (self.proc.pid, died, self.record.get("exit_signal", "-")))
        return False


def _tail_lines(anchor, relative, lines=40, cap=16384):
    """the last `lines` lines of the file RELATIVE below the folder ANCHOR (the prefix is the guest's to write), at most `cap`
    bytes read from its end, no further than its size at open. Opened by folder fd: no folder below ANCHOR and not the file
    itself may be a link (O_NOFOLLOW at each part), O_NONBLOCK so a FIFO is not waited on, and only a regular file with one
    link owned by its folder's owner is read; None otherwise or when it cannot be read"""
    parts = relative.split("/")
    fds = []
    try:
        fds.append(os.open(anchor, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC))
        for part in parts[:-1]:
            fds.append(os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fds[-1]))
        fds.append(os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=fds[-1]))
        st = os.fstat(fds[-1])
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_uid != os.fstat(fds[-2]).st_uid:
            return None
        n = min(cap, st.st_size)
        return os.pread(fds[-1], n, st.st_size - n).decode("utf-8", "replace").splitlines()[-lines:]
    except OSError:
        return None
    finally:
        for fd in fds:
            os.close(fd)


def snapshot_tasks(pid):
    tasks = []
    for tid in sorted(os.listdir("/proc/%d/task" % pid), key=int):
        try:
            with open("/proc/%d/task/%s/comm" % (pid, tid)) as f:
                comm = f.read().strip()
            with open("/proc/%d/task/%s/stat" % (pid, tid)) as f:
                state = f.read().rsplit(")", 1)[1].split()[0]
        except OSError:
            continue
        tasks.append({"tid": int(tid), "comm": comm, "state": state})
    return tasks


def profile_env(profile):
    """What selects a host profile: nothing for the default, otherwise mldr's variable."""
    return {} if profile == "default" else {PROFILE_VARIABLE: profile}


def emulation_env(mode):
    """What selects the TPIDRRO emulation: nothing when off, otherwise mldr's variable."""
    return {} if mode == "off" else {EMULATION_VARIABLE: mode}


def base_env(prefix, runtime, env_change):
    root = SYSTEM_ROOT + runtime["runtime_root"]
    env = {"DYLD_ROOT_PATH": root, "IPHONE_SIMULATOR_ROOT": root,
           "__mldr_sockpath": os.path.join(prefix, SOCKET), "__mldr_vchroot": prefix}
    for k, v in (env_change or {}).items():
        if v is None:
            env.pop(k, None)
        else:
            env[k] = v
    return env


def kill_session(sid):
    """SIGKILL whatever is left in session sid; gdb's inferior is not in gdb's process group."""
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open("/proc/%s/stat" % pid) as f:
                after_comm = f.read().rsplit(")", 1)[1].split()
            if int(after_comm[3]) == sid:
                os.kill(int(pid), signal.SIGKILL)
        except (OSError, IndexError, ValueError):
            continue


def execute(exec_dir, build, prefix, runtime, nonce, observe, deadline_s, env_change=None, args=()):
    env = base_env(prefix, runtime, env_change)
    argv = limits() + [build["artifacts"][MLDR]["path"], os.path.join(prefix, "bin", "hello"), nonce] + \
        list(args) + (["observe"] if observe else [])
    rec = {"argv": argv, "env": env, "observe": observe, "nonce": nonce, "deadline_s": deadline_s,
           "started_utc": utc_now(), "stops": {}}
    t0 = time.monotonic()
    proc = subprocess.Popen(argv, stdin=subprocess.PIPE if observe else subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, env=env, cwd=exec_dir, start_new_session=True)
    rec["pid"] = proc.pid
    lines = queue.Queue()
    out = Drain(proc.stdout, os.path.join(exec_dir, "stdout.log"), lines)
    err = Drain(proc.stderr, os.path.join(exec_dir, "stderr.log"))
    out.start()
    err.start()
    stdout_lines, timed_out = [], False
    deadline = t0 + deadline_s
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            timed_out = True
            break
        try:
            line = lines.get(timeout=min(remaining, 0.5))
        except queue.Empty:
            continue
        if line is None:
            break
        text = line.decode("utf-8", "replace")
        if len(stdout_lines) < 5000:
            stdout_lines.append(text)
        if observe and text.startswith("arm-hello-worker ") and "worker" not in rec["stops"]:
            rec["stops"]["worker"] = {"line": text, "tasks": snapshot_tasks(proc.pid), "t": round(time.monotonic() - t0, 3)}
            proc.stdin.write(b"\n")
            proc.stdin.flush()
        elif observe and text == "arm-hello-ready" and "ready" not in rec["stops"]:
            maps_path = os.path.join(exec_dir, "maps.txt")
            with open("/proc/%d/maps" % proc.pid) as f:
                maps = f.read()
            with open(maps_path, "x") as f:
                f.write(maps)
            rec["stops"]["ready"] = {"maps": maps_path, "maps_sha256": sha256_file(maps_path),
                                     "tasks": snapshot_tasks(proc.pid), "t": round(time.monotonic() - t0, 3)}
            proc.stdin.write(b"\n")
            proc.stdin.close()
    try:
        proc.wait(timeout=max(deadline - time.monotonic(), 0.1))
    except subprocess.TimeoutExpired:
        timed_out = True
    if timed_out and proc.poll() is None:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()
    out.join(5)
    err.join(5)
    rec.update({"exit": proc.returncode, "timed_out": timed_out, "seconds": round(time.monotonic() - t0, 3),
                "stdout_lines": stdout_lines, "stdout_bytes": out.total, "stderr_bytes": err.total,
                "stderr_tail": tail(os.path.join(exec_dir, "stderr.log"))})
    return rec


def execute_under_gdb(exec_dir, build, prefix, runtime, nonce, deadline_s, gdb, env_change, args=()):
    """mldr and the fixture under gdb in batch mode: where the first fatal signal stops it, x0, x8
    and the fault address there, and gdb's view of the mappings. The output is gdb.out."""
    env = base_env(prefix, runtime, env_change)
    cmds = os.path.join(exec_dir, "gdb.cmds")
    with open(cmds, "x") as f:
        f.write(GDB_COMMANDS)
    argv = limits() + [gdb["path"], "-nx", "-batch", "-x", cmds, "--args", build["artifacts"][MLDR]["path"],
                       os.path.join(prefix, "bin", "hello"), nonce] + list(args)
    rec = {"argv": argv, "env": env, "nonce": nonce, "deadline_s": deadline_s, "started_utc": utc_now(), "gdb": gdb,
           "observe": False, "stops": {}}
    out_path = os.path.join(exec_dir, "gdb.out")
    t0 = time.monotonic()
    with open(out_path, "xb") as out:
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, env=env,
                                cwd=exec_dir, start_new_session=True)
        try:
            proc.wait(timeout=deadline_s)
            timed_out = False
        except subprocess.TimeoutExpired:
            timed_out = True
        kill_session(proc.pid)
        proc.wait()
    with open(out_path, "rb") as f:
        text = f.read(STREAM_CAP).decode("utf-8", "replace")
    rec.update({"exit": proc.returncode, "timed_out": timed_out, "seconds": round(time.monotonic() - t0, 3),
                "output": out_path, "output_sha256": sha256_file(out_path), "stop": parse_gdb_stop(text),
                "stdout_lines": text.splitlines()[:5000], "stderr_tail": ""})
    return rec


def tail(path, n=4000):
    with open(path, "rb") as f:
        f.seek(0, 2)
        f.seek(max(0, f.tell() - n))
        return f.read().decode("utf-8", "replace")


# ---- what an execution shows --------------------------------------------------------------------
def parse_marker(lines, nonce):
    """The single marker line, required to carry this execution's nonce."""
    found = [MARKER.match(l) for l in lines]
    found = [m for m in found if m]
    if len(found) != 1:
        return {"ok": False, "why": "%d marker lines" % len(found)}
    m = found[0]
    res = {"nonce": m.group(1), "worker": int(m.group(2)), "other_thread": m.group(3) == "1",
           "main_tid": int(m.group(4)), "worker_tid": int(m.group(5)), "osrelease": m.group(6)}
    res["ok"] = res["nonce"] == nonce
    if not res["ok"]:
        res["why"] = "nonce %r is not this execution's %r" % (res["nonce"], nonce)
    return res


GDB_MAPPING = re.compile(r"^\s*0x([0-9a-f]+)\s+0x([0-9a-f]+)\s+0x([0-9a-f]+)\s+0x([0-9a-f]+)\s+(\S+)\s+(/.*?)\s*$", re.M)


def parse_gdb_stop(text):
    """The signal gdb stopped on, pc, x0 and x8 there, the fault address from $_siginfo, and 'info
    proc mappings' (file-backed only)."""
    sig = re.search(r"^Program received signal (SIG[A-Z0-9]+)", text, re.M)
    regs = {r: re.search(r"^%s\s+0x([0-9a-f]+)" % r, text, re.M) for r in ("pc", "x0", "x8")}
    si_addr = re.search(r"^\$1 = 0x([0-9a-f]+)$", text, re.M)
    maps = [{"start": int(m.group(1), 16), "end": int(m.group(2), 16), "offset": int(m.group(4), 16),
             "perms": m.group(5), "path": m.group(6)} for m in GDB_MAPPING.finditer(text)]
    stop = {r: int(m.group(1), 16) if m else None for r, m in regs.items()}
    stop.update(signal=sig.group(1) if sig else None, si_addr=int(si_addr.group(1), 16) if si_addr else None,
                mappings=maps)
    return stop


def stop_site(stop):
    """The file pc is in, the offset in that file and the instruction word there."""
    at = [m for m in stop["mappings"] if stop["pc"] is not None and m["start"] <= stop["pc"] < m["end"]]
    if not at or not os.path.isfile(at[0]["path"]):
        return {}
    offset = stop["pc"] - at[0]["start"] + at[0]["offset"]
    with open(at[0]["path"], "rb") as f:
        f.seek(offset)
        word = f.read(4)
    return {"file": at[0]["path"], "file_offset": offset, "file_sha256": sha256_file(at[0]["path"]),
            "instruction": word[::-1].hex()}


def judge_trap(stop, runtime):
    """Whether a stop is the runtime's own minimum-host trap as hello.lock.json measured it: SIGTRAP
    in the pinned libsystem_sim_kernel.dylib at the brk #1, with the major the check parsed from
    kern.osrelease in x0 equal to the default release's."""
    gate = LOCK["host_profiles"]["gate"]
    want_path = os.path.join(runtime["tree"], gate["manifest_path"])
    rec = dict({"signal": stop["signal"], "pc": stop["pc"], "x0": stop["x0"]}, **stop_site(stop))
    default_major = int(LOCK["host_profiles"]["default"]["kern_osrelease"].split(".")[0])
    checks = {
        "sigtrap": stop["signal"] == "SIGTRAP",
        "in_pinned_gate_image": "file" in rec and os.path.realpath(rec["file"]) == os.path.realpath(want_path)
        and rec["file_sha256"] == gate["sha256"] == runtime["manifest"].get(gate["manifest_path"], {}).get("sha256"),
        "at_gate_offset": rec.get("file_offset") == gate["trap_offset"],
        "gate_instruction": rec.get("instruction") == gate["trap_instruction"],
        "gate_parsed_default_major": stop["x0"] == default_major,
    }
    return rec, checks


def judge_unemulated(stop, runtime):
    """Whether a stop without the emulation is the TPIDRRO fault hello.lock.json measured: SIGSEGV at
    the pinned dyld_sim load, with the base register 0 and the fault address the load computed."""
    pin = LOCK["host_experimental"]["tpidrro_emulation"]
    want = pin["unemulated_fault"]
    image = pin["images"][want["image"]]
    rec = dict({"signal": stop["signal"], "pc": stop["pc"], "x8": stop["x8"], "si_addr": stop["si_addr"]},
               **stop_site(stop))
    checks = {
        "sigsegv": stop["signal"] == "SIGSEGV",
        "in_pinned_image": "file" in rec
        and os.path.realpath(rec["file"]) == os.path.realpath(os.path.join(runtime["tree"], image["manifest_path"]))
        and rec["file_sha256"] == image["sha256"] == runtime["manifest"].get(image["manifest_path"], {}).get("sha256"),
        "at_pinned_offset": rec.get("file_offset") == want["fault_offset"],
        "pinned_instruction": rec.get("instruction") == want["instruction"],
        "base_register_zero": stop["x8"] == want["register_value"],
        "fault_address": stop["si_addr"] == want["si_addr"],
    }
    return rec, checks


def parse_emulation(text):
    """The TPIDRRO emulation's stderr lines: mldr's prebinding, the announcement, first hit per thread
    and site, declines, and the exit summary with per-thread counts (written only when the process
    exits normally). Hits keep their order among the declines (pos, the offset in text)."""
    hits = [{"site": m.group(1), "tid": int(m.group(2)), "thread": int(m.group(3), 16), "tsd": int(m.group(4), 16),
             "pc": int(m.group(5), 16), "addr": int(m.group(6), 16), "image": int(m.group(7), 16), "pos": m.start()}
            for m in EMU_HIT.finditer(text)]
    declined = [{"reason": m.group(1), "signal": int(m.group(2)), "code": int(m.group(3)), "pc": int(m.group(4), 16),
                 "addr": int(m.group(5), 16), "pos": m.start()} for m in EMU_DECLINED.finditer(text)]
    summaries = EMU_SUMMARY.findall(text)
    summary = None
    if len(summaries) == 1:
        s = summaries[0]
        summary = {"status": int(s[0]), "hits": int(s[1]), "sites": {s[2]: int(s[3]), s[4]: int(s[5]), s[6]: int(s[7])},
                   "threads": int(s[8]), "untracked": int(s[9]), "declined": int(s[10]), "emulate_ticks": int(s[11]),
                   "cntfrq": int(s[12])}
        summary["emulate_seconds"] = summary["emulate_ticks"] / summary["cntfrq"] if summary["cntfrq"] else None
    threads = [{"tid": int(m.group(1)), "thread": int(m.group(2), 16), "tsd": int(m.group(3), 16),
                "sites": {m.group(4): int(m.group(5)), m.group(6): int(m.group(7)), m.group(8): int(m.group(9))}}
               for m in EMU_THREAD.finditer(text)]
    prebound_images = [{"name": m.group(1), "path": m.group(2), "sha256": m.group(3),
                        "dev": [int(m.group(4)), int(m.group(5))], "inode": int(m.group(6)), "base": int(m.group(7), 16),
                        "vma": [int(m.group(8), 16), int(m.group(9), 16)]} for m in EMU_PREBOUND_IMAGE.finditer(text)]
    prebound_sites = [{"site": int(m.group(1)), "image": m.group(2), "pc": int(m.group(3), 16)}
                      for m in EMU_PREBOUND_SITE.finditer(text)]
    not_prebound = [{"image": m.group(1), "reason": m.group(2) if m.group(1) else m.group(3)}
                    for m in EMU_NOT_PREBOUND.finditer(text)]
    count = EMU_PREBOUND_COUNT.findall(text)
    return {"announced": LOCK["host_experimental"]["tpidrro_emulation"]["announcement"] in text, "hits": hits,
            "declined": declined, "summary": summary, "summaries": len(summaries), "threads": threads,
            "declines": {m.group(1): int(m.group(2)) for m in EMU_DECLINES.finditer(text)},
            "prebound_images": prebound_images, "prebound_sites": prebound_sites, "not_prebound": not_prebound,
            "announced_prebound": int(count[0]) if len(count) == 1 else None,
            "any_line": "darling: tpidrro-emulation" in text}


def maps_dev(text):
    """/proc/<pid>/maps prints the device as hex major:minor."""
    major, minor = text.split(":")
    return [int(major, 16), int(minor, 16)]


def prebound_site(e, name):
    """The prebound site line and image line for the lock's site called name, or (None, None)."""
    pin = LOCK["host_experimental"]["tpidrro_emulation"]
    index = [s["name"] for s in pin["sites"]].index(name)
    image_name = pin["images"][pin["sites"][index]["image"]]["emulation_name"]
    sites = [s for s in e["prebound_sites"] if s["site"] == index and s["image"] == image_name]
    images = [i for i in e["prebound_images"] if i["name"] == image_name]
    if len(sites) != 1 or len(images) != 1:
        return None, None
    return sites[0], images[0]


def judge_prebinding(e, runtime, maps_text=None, binding=None):
    """mldr's prebinding against the lock's pins and the receipt-verified runtime tree: each pinned
    image authenticated once, as its file under the runtime root with the pinned hash, and each site
    bound at that image's base plus its pinned load offset. With the maps of the live process, the
    bound mapping must be the one the process has for that file then (range, r-xp, offset 0, device
    and inode), and the file this harness hashed there the pinned one."""
    pin = LOCK["host_experimental"]["tpidrro_emulation"]
    names = sorted(img["emulation_name"] for img in pin["images"].values())
    files_ok = len(e["prebound_images"]) == len(names)
    for key, want in pin["images"].items():
        got = [i for i in e["prebound_images"] if i["name"] == want["emulation_name"]]
        path = os.path.realpath(os.path.join(runtime["tree"], want["manifest_path"]))
        files_ok = files_ok and len(got) == 1 and got[0]["path"] == path and got[0]["sha256"] == want["sha256"] \
            == runtime["manifest"].get(want["manifest_path"], {}).get("sha256") and got[0]["base"] == got[0]["vma"][0]
    sites_ok = len(e["prebound_sites"]) == len(pin["sites"])
    for site in pin["sites"]:
        got, image = prebound_site(e, site["name"])
        sites_ok = sites_ok and got is not None and got["pc"] == image["base"] + site["fault_offset"] \
            and image["vma"][0] <= got["pc"] < image["vma"][1]
    checks = {"prebound_every_pinned_image_once": sorted(i["name"] for i in e["prebound_images"]) == names,
              "prebound_images_are_receipt_files": files_ok,
              "prebound_every_site_at_pinned_offset": sites_ok,
              "nothing_left_unbound": not e["not_prebound"],
              "announced_every_site_prebound": e["announced_prebound"] == len(pin["sites"])}
    if maps_text is not None:
        maps = parse_maps(maps_text)
        hashed = {f["path"]: f for f in (binding or {}).get("mapped_files", [])}
        live = bool(e["prebound_images"])
        for img in e["prebound_images"]:
            at = [m for m in maps if m["path"] == img["path"] and m["offset"] == 0 and m["perms"] == "r-xp"]
            live = live and len(at) == 1 and [at[0]["start"], at[0]["end"]] == img["vma"] \
                and at[0]["inode"] == img["inode"] and maps_dev(at[0]["dev"]) == img["dev"]
        checks["prebound_mappings_live_at_capture"] = live
        checks["prebound_files_hashed_as_pinned_at_capture"] = bool(e["prebound_images"]) and all(
            hashed.get(img["path"], {}).get("ok") is True and hashed[img["path"]]["sha256"] == img["sha256"]
            for img in e["prebound_images"])
    return checks


def hits_at_prebound_sites(e):
    """Every hit line names a prebound site: its pc is the bound pc and its image the bound base."""
    ok = bool(e["hits"])
    for hit in e["hits"]:
        site, image = prebound_site(e, hit["site"]) if hit["site"] in SITE_NAMES else (None, None)
        ok = ok and site is not None and hit["pc"] == site["pc"] and hit["image"] == image["base"]
    return ok


def own_tsd(record):
    """A hit or thread line's base is its Darwin thread's own TSD (hello.lock.json tsd_offset)."""
    return record["tsd"] == record["thread"] + LOCK["host_experimental"]["tpidrro_emulation"]["tsd_offset"]


def identities_consistent(e):
    """One Darwin thread and base per native thread, across its hit lines and its thread line, each
    base that thread's own TSD, and no two native threads sharing either."""
    seen = {}
    for rec in e["hits"] + e["threads"]:
        seen.setdefault(rec["tid"], set()).add((rec["thread"], rec["tsd"]))
    pairs = [next(iter(v)) for v in seen.values() if len(v) == 1]
    return bool(seen) and len(pairs) == len(seen) and all(own_tsd(r) for r in e["hits"] + e["threads"]) \
        and len({p[0] for p in pairs}) == len(pairs) and len({p[1] for p in pairs}) == len(pairs)


def host_dyld_main_thread(build, maps_text, prefix):
    """Where host dyld's _main_thread is in this process: its symbol in build L's dyld (one N_SECT,
    non-debug entry named __main_thread) relative to __TEXT, plus where the prefix's usr/lib/dyld
    is mapped from offset 0. The main thread's Darwin thread, independently of mldr."""
    with open(build["artifacts"][HOST_FILES["usr/lib/dyld"]]["path"], "rb") as f:
        data = f.read()
    value = macho_symbol(data, "__main_thread")
    text = macho_text_vmaddr(data)
    at = [m for m in parse_maps(maps_text) if m["path"] == os.path.join(prefix, "usr/lib/dyld") and m["offset"] == 0]
    if value is None or text is None or len(at) != 1:
        return None
    return at[0]["start"] + value - text


def macho_commands(data):
    """(cmd, offset) of each load command of a thin 64-bit Mach-O."""
    magic, ncmds = struct.unpack_from("<I", data, 0)[0], struct.unpack_from("<I", data, 16)[0]
    if magic != 0xfeedfacf:
        return []
    out, p = [], 32
    for _ in range(ncmds):
        cmd, size = struct.unpack_from("<II", data, p)
        out.append((cmd, p))
        p += size
    return out


def macho_text_vmaddr(data):
    for cmd, p in macho_commands(data):
        if cmd == 0x19 and data[p + 8:p + 24].rstrip(b"\0") == b"__TEXT":
            return struct.unpack_from("<Q", data, p + 24)[0]
    return None


def macho_symbol(data, name):
    """n_value of the single defined (N_SECT), non-debug symbol called name, or None."""
    for cmd, p in macho_commands(data):
        if cmd != 0x2:  # LC_SYMTAB
            continue
        symoff, nsyms, stroff, strsize = struct.unpack_from("<IIII", data, p + 8)
        found = []
        for i in range(nsyms):
            strx, ntype, _sect, _desc, value = struct.unpack_from("<IBBHQ", data, symoff + 16 * i)
            if ntype & 0xe0 or ntype & 0x0e != 0x0e or strx >= strsize:
                continue
            end = data.index(b"\0", stroff + strx)
            if data[stroff + strx:end] == name.encode():
                found.append(value)
        return found[0] if len(found) == 1 else None
    return None


def tls_seed(nonce, role):
    """fixtures/tls.c's seed: FNV-1a over the nonce, then the role."""
    h = 1469598103934665603
    for b in nonce.encode():
        h = ((h ^ b) * 1099511628211) & 0xFFFFFFFFFFFFFFFF
    return ((h ^ role) * 1099511628211) & 0xFFFFFFFFFFFFFFFF


def parse_tls_marker(lines, nonce):
    """The TLS fixture's single marker line, required to carry this execution's nonce."""
    found = [m for m in (TLS_MARKER.match(l) for l in lines) if m]
    if len(found) != 1:
        return {"ok": False, "why": "%d marker lines" % len(found)}
    g = found[0].groups()
    res = {"nonce": g[0], "main_tid": int(g[1]), "worker_tid": int(g[2]), "main_self": int(g[3], 16),
           "worker_self": int(g[4], 16), "main_addr": int(g[5], 16), "worker_addr": int(g[6], 16),
           "main_value": int(g[7], 16), "worker_value": int(g[8], 16), "main_stable": g[9] == "1",
           "worker_stable": g[10] == "1", "rereads": int(g[11])}
    res["ok"] = res["nonce"] == nonce
    if not res["ok"]:
        res["why"] = "nonce %r is not this execution's %r" % (res["nonce"], nonce)
    return res


def judge_tls(rec, maps_text=None, main_thread=None):
    """The TLS fixture's run. Observed (maps_text from the stop where both threads are alive after
    every call), every __tlv_get_addr hit must also be at libdyld's prebound site, whose mapping is
    the receipt's file where dyld reports libdyld with its pinned UUID, on exactly the marker's two
    Linux threads, each with the Darwin thread its own pthread_self names and that thread's TSD."""
    m, e = rec["tls_marker"], rec["emulation"]
    pin = LOCK["host_experimental"]["tpidrro_emulation"]
    tlv = pin["sites"][2]["name"]
    per_tid = {t["tid"]: t for t in e["threads"]}
    both = [per_tid.get(m.get("main_tid")), per_tid.get(m.get("worker_tid"))]
    # each thread takes the address rereads + 2 times, each through __tlv_get_addr
    calls = m.get("rereads", 0) + 2
    checks = {
        "exit_0": rec["exit"] == 0 and not rec["timed_out"],
        "marker_nonce": m.get("ok") is True,
        "two_threads": m.get("main_tid") is not None and m.get("main_tid") != m.get("worker_tid"),
        "distinct_addresses": m.get("main_addr") is not None and m.get("main_addr") != m.get("worker_addr"),
        "main_holds_own_value": m.get("ok") is True and m.get("main_value") == tls_seed(m["nonce"], 1),
        "worker_holds_own_value": m.get("ok") is True and m.get("worker_value") == tls_seed(m["nonce"], 2),
        "stable_across_yields": m.get("main_stable") is True and m.get("worker_stable") is True and m.get("rereads", 0) > 0,
        "tlv_emulated_on_both_threads": all(t is not None and t["sites"].get(tlv, 0) >= calls for t in both),
        "distinct_tsd_bases": all(t is not None for t in both) and both[0]["tsd"] != both[1]["tsd"],
    }
    if maps_text is None:
        return checks
    tlv_hits = [h for h in e["hits"] if h["site"] == tlv]
    by_tid = {h["tid"]: h for h in tlv_hits}
    site, image = prebound_site(e, tlv)
    stop = rec["stops"].get("ready", {})
    live_tids = {t["tid"] for t in stop.get("tasks", [])}
    images = [i for i in rec.get("binding", {}).get("images", []) if i["path"].endswith("/" + "usr/lib/system/libdyld.dylib")]
    uuid = pin["images"]["libdyld"]["uuid"].replace("-", "").lower()
    checks.update({
        "both_threads_live_at_capture": m.get("main_tid") in live_tids and m.get("worker_tid") in live_tids,
        "tlv_hits_on_exactly_the_two_threads": len(tlv_hits) == 2
        and set(by_tid) == {m.get("main_tid"), m.get("worker_tid")},
        "tlv_hits_at_prebound_libdyld_site": site is not None and len(tlv_hits) == 2
        and all(h["pc"] == site["pc"] and h["image"] == image["base"] for h in tlv_hits),
        "libdyld_reported_at_prebound_base_with_pinned_uuid": site is not None and len(images) == 1
        and images[0]["ok"] is True and images[0]["header"] == image["base"] and images[0]["uuid"] == uuid,
        "tlv_hit_threads_are_pthread_self": len(tlv_hits) == 2
        and by_tid.get(m.get("main_tid"), {}).get("thread") == m.get("main_self")
        and by_tid.get(m.get("worker_tid"), {}).get("thread") == m.get("worker_self"),
        "tlv_hit_bases_are_own_tsd": len(tlv_hits) == 2 and all(own_tsd(h) for h in tlv_hits)
        and len({h["tsd"] for h in tlv_hits}) == 2,
        "main_thread_is_host_dyld_main_thread": main_thread is not None
        and by_tid.get(m.get("main_tid"), {}).get("thread") == main_thread,
    })
    return checks


def unimplemented_calls(paths):
    """Fail-closed host exports an execution called, from the abort reasons it printed."""
    names = set()
    for path in paths:
        if os.path.exists(path):
            with open(path, "rb") as f:
                names.update(UNIMPLEMENTED.findall(f.read(STREAM_CAP).decode("utf-8", "replace")))
    return sorted(names)


def read_capped(path):
    if not os.path.exists(path):
        return ""
    with open(path, "rb") as f:
        return f.read(STREAM_CAP).decode("utf-8", "replace")


def parse_maps(text):
    out = []
    for line in text.splitlines():
        parts = line.split(None, 5)
        if len(parts) < 5:
            continue
        start, end = (int(x, 16) for x in parts[0].split("-"))
        out.append({"start": start, "end": end, "perms": parts[1], "offset": int(parts[2], 16), "dev": parts[3],
                    "inode": int(parts[4]), "path": parts[5].strip() if len(parts) > 5 else ""})
    return out


def parse_images(lines):
    out = []
    for l in lines:
        m = IMAGE.match(l)
        if m:
            out.append({"index": int(m.group(1)), "uuid": m.group(2), "header": int(m.group(3), 16),
                        "slide": int(m.group(4), 16), "path": m.group(5)})
    count = [int(l.split()[1]) for l in lines if l.startswith("arm-hello-images ")]
    return out, (count[0] if len(count) == 1 else None)


def darwin_to_linux(path, prefix):
    """Where a path the Darwin process names lives on Linux under Darling's vchroot. The path is
    normalised as a Darwin path first, so '..' can never climb out of the prefix."""
    path = os.path.normpath("/" + path.lstrip("/"))
    if path == SYSTEM_ROOT or path.startswith(SYSTEM_ROOT + "/"):
        return path[len(SYSTEM_ROOT):] or "/"
    return os.path.join(prefix, path.lstrip("/"))


def file_uuid(path):
    with open(path, "rb") as f:
        data = f.read()
    img, slices = macho.arm64_image(data)
    if img is None:
        return None, None
    return img.uuid, img.base


def bind(maps_text, images, prefix, runtime, prefix_files, hash_cache):
    """Files mapped into the process and images dyld reports, bound to the pinned inputs."""
    maps = parse_maps(maps_text)
    tree = runtime["tree"] + "/"
    mapped = sorted({m["path"] for m in maps if m["path"].startswith("/")})
    files, problems = [], []
    for path in mapped:
        if path not in hash_cache:
            hash_cache[path] = sha256_file(path) if os.path.isfile(path) else None
        got = hash_cache[path]
        entry = {"path": path, "sha256": got}
        if path.startswith(tree):
            rel = path[len(tree):]
            want = runtime["manifest"].get(rel, {}).get("sha256")
            entry.update(kind="runtime", manifest_path=rel, manifest_sha256=want, ok=got is not None and got == want)
        elif path.startswith(prefix + "/"):
            rel = path[len(prefix) + 1:]
            want = prefix_files.get(rel)
            entry.update(kind="prefix", prefix_path=rel, expected_sha256=want, ok=got is not None and got == want)
        else:
            entry.update(kind="host-linux", ok=None)
        if entry["ok"] is False:
            problems.append("mapped %s does not match its pin" % path)
        files.append(entry)
    bound = []
    for img in images:
        linux = darwin_to_linux(img["path"], prefix)
        rec = dict(img, linux_path=linux)
        if not os.path.isfile(linux):
            rec["ok"] = False
            problems.append("image %d %s has no file at %s" % (img["index"], img["path"], linux))
            bound.append(rec)
            continue
        real = os.path.realpath(linux)
        uuid, slice_offset = file_uuid(real)
        at = [m for m in maps if m["start"] <= img["header"] < m["end"]]
        rec.update(real_path=real, file_uuid=uuid, uuid_ok=uuid == img["uuid"],
                   header_mapping=at[0] if at else None,
                   header_mapped_ok=bool(at) and at[0]["path"].startswith("/")
                   and os.path.realpath(at[0]["path"]) == real and at[0]["offset"] == slice_offset)
        rec["ok"] = rec["uuid_ok"] and rec["header_mapped_ok"]
        if not rec["ok"]:
            problems.append("image %d %s: uuid_ok=%s header_mapped_ok=%s" % (img["index"], img["path"], rec["uuid_ok"],
                                                                               rec["header_mapped_ok"]))
        bound.append(rec)
    kinds = {}
    for f in files:
        kinds.setdefault(f["kind"], 0)
        kinds[f["kind"]] += 1
    return {"mapped_files": files, "mapped_by_kind": kinds, "images": bound, "problems": problems,
            "runtime_files_bound": sum(1 for f in files if f["kind"] == "runtime" and f["ok"]),
            "prefix_files_bound": sum(1 for f in files if f["kind"] == "prefix" and f["ok"]),
            "images_bound": sum(1 for b in bound if b["ok"])}


# ---- fault controls and the native probe ----------------------------------------------------------
# fixtures/fault.c modes, the reason the emulation must decline each one's fault for, and the pinned
# image whose offset the mode takes as its argument (hello.lock.json sites)
FAULT_CONTROLS = [("null", "no_pinned_site", None), ("ownsite", "image_not_prebound", None),
                  ("nobase", "no_tsd_base", None), ("badbase", "tsd_not_established", None),
                  ("bogusbase", "tsd_not_established", None), ("forgedbase", "tsd_not_established", None),
                  ("otherbase", "tsd_not_established", None), ("anonsite", "image_not_prebound", "dyld_sim"),
                  ("filecopy", "image_not_prebound", "dyld_sim"), ("remap", "image_not_prebound", "dyld_sim"),
                  ("writable", "image_not_prebound", "dyld_sim"), ("wprotect", "mapping_changed", "libdyld"),
                  ("reuse", "mapping_changed", "libdyld")]
THREAD_MODES = ("nobase", "badbase", "bogusbase", "forgedbase", "otherbase")
FILE_COPY = "fault-dyld_sim-copy"  # what the filecopy mode writes in its working directory, the prefix


def fault_argument(image):
    """dyld_sim: the image offset of the first word of its first pinned sequence; libdyld: of its
    pinned load."""
    sites = LOCK["host_experimental"]["tpidrro_emulation"]["sites"]
    if image == "dyld_sim":
        return sites[0]["words"][0][0]
    return "0x%x" % sites[2]["fault_offset"]


def judge_fault(rec, mode, reason, runtime):
    """One fault control: after the positive __tlv_get_addr hits on main (and, for the thread
    modes, on the worker, which then printed the setup line), exactly one decline, for reason, where
    the mode put the fault, and the process killed by SIGSEGV."""
    e = rec["emulation"]
    pin = LOCK["host_experimental"]["tpidrro_emulation"]
    tlv_site, libdyld = prebound_site(e, SITE_NAMES[2])
    tlv_hits = [h for h in e["hits"] if h["site"] == SITE_NAMES[2]]
    setups = [m for m in (FAULT_SETUP.match(l) for l in rec["stdout_lines"]) if m]
    setup = {"nonce": setups[0].group(1), "mode": setups[0].group(2), "tid": int(setups[0].group(3)),
             "what": setups[0].group(4), "value": int(setups[0].group(5), 16)} if len(setups) == 1 else None
    declined = e["declined"]
    d = declined[0] if len(declined) == 1 else None
    want_hits = 2 if mode in THREAD_MODES else 1
    main = tlv_hits[0] if tlv_hits else None
    checks = {
        "killed_by_sigsegv": rec["exit"] == -signal.SIGSEGV and not rec["timed_out"],
        "no_marker": not any(FAULT_MARKER.match(l) for l in rec["stdout_lines"]),
        "emulation_announced": e["announced"],
        "declined_once_for_%s" % reason: [x["reason"] for x in declined] == [reason],
        "no_summary": e["summaries"] == 0,
        "positive_tlv_hits_before_the_decline": len(tlv_hits) == want_hits and d is not None
        and all(h["pos"] < d["pos"] and tlv_site is not None and h["pc"] == tlv_site["pc"]
                and h["image"] == libdyld["base"] and own_tsd(h) for h in tlv_hits)
        and main["tid"] == rec["pid"],
        "setup_line": (setup is None and not setups) if mode in ("null", "ownsite")
        else setup is not None and setup["nonce"] == rec["nonce"] and setup["mode"] == mode,
    }
    checks.update(judge_prebinding(e, runtime))
    prebound_pcs = {s["pc"] for s in e["prebound_sites"]}
    if mode in ("null", "ownsite"):
        checks["fault_at_0x18_off_every_bound_site"] = d is not None and d["addr"] == 0x18 and d["pc"] not in prebound_pcs
    elif mode in THREAD_MODES:
        worker = tlv_hits[1] if len(tlv_hits) == 2 else None
        checks["worker_hit_its_own_base_first"] = worker is not None and setup is not None and worker["tid"] == setup["tid"] \
            and worker["tid"] != main["tid"] and worker["thread"] != main["thread"] and worker["tsd"] != main["tsd"]
        checks["fault_at_bound_tlv_site"] = d is not None and tlv_site is not None and main is not None \
            and d["pc"] == tlv_site["pc"] and d["addr"] == main["addr"]
        if setup is not None and main is not None:
            base, bases = setup["value"], {h["tsd"] for h in tlv_hits}
            checks["base_as_the_mode_sets_it"] = {
                "nobase": base == 0,
                "otherbase": base == main["tsd"] and setup["tid"] != main["tid"],
            }.get(mode, base != 0 and base % 4096 == 0 and base not in bases)
        else:
            checks["base_as_the_mode_sets_it"] = False
    elif mode in ("anonsite", "filecopy", "remap", "writable"):
        dyld_sim = [i for i in e["prebound_images"] if i["name"] == pin["images"]["dyld_sim"]["emulation_name"]]
        checks["fault_at_the_copy_s_pinned_load"] = d is not None and setup is not None and d["addr"] == 0x18 \
            and d["pc"] == setup["value"] + pin["sites"][0]["fault_offset"] and d["pc"] not in prebound_pcs \
            and len(dyld_sim) == 1 and not dyld_sim[0]["vma"][0] <= setup["value"] < dyld_sim[0]["vma"][1]
        if mode == "filecopy":
            copy = rec.get("file_copy") or {}
            checks["file_copy_is_byte_identical"] = copy.get("sha256") == pin["images"]["dyld_sim"]["sha256"]
    else:
        checks["fault_at_bound_tlv_site"] = d is not None and tlv_site is not None and d["pc"] == tlv_site["pc"] \
            and main is not None and d["addr"] == main["addr"]
        checks["changed_the_bound_site_s_page"] = setup is not None and tlv_site is not None and main is not None \
            and setup["value"] == tlv_site["pc"] & ~0xfff and setup["tid"] == main["tid"]
    return checks


# The native probe's checks in the order it must print them, with the outcome each must have:
# prebinding (genuine first); each bound-mapping lifecycle case in a child with its own binding,
# positive first, the Standards review's whole-mapping counterexample at 070a24d first among them;
# then positive emulations, the reviewer's counterexamples at eb8ac475 and the other refusals in
# the parent. A name that is missing, extra or out of order fails.
PROBE_CHECKS = [
    ("prebind_genuine_mapped_once", "3:"), ("prebind_nothing_mapped", "0:not_mapped,not_mapped"),
    ("prebind_root_unset", "0:DYLD_ROOT_PATH_is_not_set"),
    ("prebind_root_not_under_system_root", "0:DYLD_ROOT_PATH_is_not_under_/Volumes/SystemRoot"),
    ("prebind_root_two_paths", "0:DYLD_ROOT_PATH_names_more_than_one_path"),
    ("prebind_last_byte_changed_copies", "0:sha256,sha256"),
    ("prebind_symlinks_out_of_root", "0:outside_runtime_root,outside_runtime_root"),
    ("prebind_mapped_twice", "0:mapped_more_than_once,mapped_more_than_once"),
    ("prebind_writable_mapping_only", "0:not_mapped,not_mapped"),
    ("prebind_shared_mapping_only", "0:not_mapped,not_mapped"),
    ("prebind_anonymous_copies_only", "0:not_mapped,not_mapped"),
] + [("%s.%s" % (case, name), want) for case, checks in [
    ("whole_mapping_seen_by_lookup", [
        ("prebind", "3"), ("genuine_site_at", "1"), ("genuine_tlv", "emulated"), ("unmapped_site_at", "-3"),
        ("remapped_maps_line", "same"), ("remapped_site_at", "-5"), ("remapped_tlv", "binding_revoked"),
        ("dyld_sim_binding_kept", "emulated"),
    ]),
    ("whole_mapping_seen_by_fault", [
        ("prebind", "3"), ("genuine_tlv", "emulated"), ("unmapped_fetch", "mapping_changed"),
        ("remapped_maps_line", "same"), ("remapped_tlv", "binding_revoked"), ("remapped_site_at", "-5"),
    ]),
    ("revoked_for_every_thread", [
        ("prebind", "3"), ("thread_b_genuine_tlv", "emulated"), ("main_genuine_tlv", "emulated"),
        ("thread_b_unmapped_site_at", "-3"), ("main_remapped_tlv", "binding_revoked"),
        ("thread_b_remapped_tlv", "binding_revoked"),
    ]),
    ("page_anonymous_copy", [
        ("prebind", "3"), ("genuine_tlv", "emulated"), ("replaced_tlv", "mapping_changed"),
        ("replaced_tlv_again", "binding_revoked"),
    ]),
    ("page_file_copy", [
        ("prebind", "3"), ("genuine_tlv", "emulated"), ("replaced_tlv", "mapping_changed"),
        ("replaced_tlv_again", "binding_revoked"),
    ]),
    ("page_genuine_mapped_back", [
        ("prebind", "3"), ("genuine_tlv", "emulated"), ("mapped_back_site_at", "-4"),
        ("mapped_back_tlv", "binding_revoked"),
    ]),
    ("protection_removed_then_restored", [
        ("prebind", "3"), ("genuine_site_0", "emulated"), ("inaccessible_fetch", "si_code"),
        ("restored_maps_line", "same"), ("restored_site_at", "-5"), ("restored_site_0", "binding_revoked"),
    ]),
    ("words_changed_then_restored", [
        ("prebind", "3"), ("genuine_site_0", "emulated"), ("changed_site_0", "bound_site_words"),
        ("restored_maps_line", "same"), ("restored_site_0", "binding_revoked"),
        ("restored_site_1", "binding_revoked"), ("libdyld_binding_kept", "emulated"),
    ]),
    ("writable_then_restored", [
        ("prebind", "3"), ("genuine_site_0", "emulated"), ("writable_site_0", "mapping_changed"),
        ("restored_site_0", "binding_revoked"),
    ]),
    ("identical_remap_between_lookups", [
        ("prebind", "3"), ("genuine_site_at", "1"), ("genuine_tlv", "emulated"), ("remapped_maps_line", "same"),
    ]),
] for name, want in checks] + [
    ("refused_before_prebind", "image_not_prebound"), ("prebind_genuine", "3"), ("bound_site_0", "1"),
    ("bound_site_1", "1"), ("bound_site_2", "1"), ("emulated_dyld_sim_site_0", "emulated"),
    ("emulated_dyld_sim_site_1", "emulated"), ("emulated_tlv", "emulated"),
    ("emulated_tlv_second_thread", "emulated"), ("anonymous_rw_image_copy", "image_not_prebound"),
    ("unrelated_base_nonzero_self_slot", "tsd_not_established"),
    ("unrelated_base_zero_self_slot", "tsd_not_established"), ("si_code_accerr", "si_code"),
    ("fault_address_not_computed", "address"), ("anonymous_rx_image_copy", "image_not_prebound"),
    ("identical_file_copy_mapped_rx", "image_not_prebound"), ("genuine_file_mapped_again_rx", "image_not_prebound"),
    ("genuine_file_mapped_rwx", "image_not_prebound"), ("own_executable_words", "image_not_prebound"),
    ("no_pinned_words", "no_pinned_site"), ("one_word_past_the_load", "no_pinned_site"), ("sigbus", "signal"),
    ("context_fault_address_differs", "context"), ("base_register_not_masked_tpidrro", "base_register"),
    ("tlv_index_not_the_key", "index"), ("forged_copy_of_own_tsd", "tsd_not_established"),
    ("other_live_thread_base", "tsd_not_established"), ("other_live_thread_base_tlv", "tsd_not_established"),
    ("no_tsd_base", "no_tsd_base"), ("no_established_thread", "no_established_thread"),
    ("self_slot_names_another_thread", "bad_tsd_base"), ("established_base_misaligned", "bad_tsd_base"),
    ("forked_child", "other_process"),
]
# What the binding cannot tell apart, as the probe must observe it (hello.lock.json binding_limits):
# the genuine file mapped again over exactly the bound range between two lookups that both find it.
# Recorded as limits, not as refusals; a change in what is observed fails the run, so the stated
# limit cannot drift from the behaviour.
PROBE_LIMITS = [("identical_remap_between_lookups.remapped_site_at", "1"),
                ("identical_remap_between_lookups.remapped_tlv", "emulated")]
PROBE_EMULATION = "src/external/xnu/darling/src/libsystem_kernel/emulation/src/xnu_syscall/machdep/impl/tpidrro_emulation.c"
PROBE_MLDR = "src/startup/mldr/elfcalls"


def native_probe(run, build, runtime):
    """probe/tpidrro_probe.c compiled for Linux with build L's patched tpidrro_emulation.c and mldr
    tpidrro.c (compiler on the lab's compile CPUs), run once under the lab limits in its own
    directory. The runtime files are hashed again afterwards."""
    out = new_dir(os.path.join(run, "p-native"))
    work = new_dir(os.path.join(out, "work"))
    src, include = build["source_dir"], os.path.join(HERE, "probe", "include")
    mldr = os.path.join(src, PROBE_MLDR)
    sources = {"probe/tpidrro_probe.c": os.path.join(HERE, "probe", "tpidrro_probe.c"),
               PROBE_EMULATION: os.path.join(src, PROBE_EMULATION),
               PROBE_MLDR + "/tpidrro.c": os.path.join(mldr, "tpidrro.c"),
               PROBE_MLDR + "/tpidrro.h": os.path.join(mldr, "tpidrro.h"),
               PROBE_MLDR + "/elfcalls.h": os.path.join(mldr, "elfcalls.h")}
    for root, _dirs, files in os.walk(include):
        for name in files:
            path = os.path.join(root, name)
            sources[os.path.relpath(path, HERE)] = path
    cc = os.path.realpath(shutil.which("cc") or "/usr/bin/cc")
    version = subprocess.run([cc, "--version"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    lim = LOCK["limits"]
    binary = os.path.join(out, "tpidrro-probe")
    compile_argv = [shutil.which("taskset"), "-c", lim["compile_cpus"], shutil.which("prlimit"),
                    "--as=%d" % lim["address_space_bytes"], "--", shutil.which("nice"), "-n", str(lim["nice"]), cc,
                    "-std=gnu11", "-O2", "-Wall", "-D_GNU_SOURCE", "-I" + include, "-I" + mldr,
                    '-DEMULATION_SOURCE="%s"' % sources[PROBE_EMULATION], sources["probe/tpidrro_probe.c"],
                    sources[PROBE_MLDR + "/tpidrro.c"], "-o", binary, "-lpthread"]
    rec = {"dir": out, "sources": {k: {"path": v, "sha256": sha256_file(v)} for k, v in sorted(sources.items())},
           "compiler": {"path": cc, "sha256": sha256_file(cc),
                        "version": version.stdout.decode("utf-8", "replace").splitlines()[:1]},
           "compile": {"argv": compile_argv, "exit": run_logged(compile_argv, os.path.join(out, "compile.log"))}}
    with open(os.path.join(out, "compile.log"), "rb") as f:
        rec["compile"]["log_lines"] = f.read().decode("utf-8", "replace").splitlines()[1:]
    rec["compile"]["warnings"] = sum(1 for l in rec["compile"]["log_lines"] if "warning:" in l)
    if rec["compile"]["exit"] != 0:
        return rec
    rec["binary_sha256"] = sha256_file(binary)
    argv = limits() + [binary, runtime["runtime_root"], work]
    t0 = time.monotonic()
    with open(os.path.join(out, "stdout.log"), "xb") as so, open(os.path.join(out, "stderr.log"), "xb") as se:
        try:
            res = subprocess.run(argv, stdout=so, stderr=se, cwd=out, timeout=LOCK["limits"]["deadline_seconds"])
            code, timed_out = res.returncode, False
        except subprocess.TimeoutExpired:
            code, timed_out = None, True
    text = read_capped(os.path.join(out, "stdout.log"))
    checks = []
    for line in text.splitlines():
        m = PROBE_CHECK.match(line)
        if m:
            checks.append({"name": m.group(1), "want": m.group(2), "got": m.group(3), "ok": m.group(4) == "1",
                           "detail": m.group(5) or ""})
    noted = [{"name": m.group(1), "observed": m.group(2), "detail": m.group(3) or ""}
             for m in (PROBE_LIMIT.match(l) for l in text.splitlines()) if m]
    summary = [PROBE_SUMMARY.match(l) for l in text.splitlines()]
    summary = [m for m in summary if m]
    pin = LOCK["host_experimental"]["tpidrro_emulation"]["images"]
    rec.update({"argv": argv, "exit": code, "timed_out": timed_out, "seconds": round(time.monotonic() - t0, 3),
                "stdout": os.path.join(out, "stdout.log"), "stdout_sha256": sha256_file(os.path.join(out, "stdout.log")),
                "stderr": os.path.join(out, "stderr.log"), "stderr_sha256": sha256_file(os.path.join(out, "stderr.log")),
                "checks": checks, "limits": noted,
                "summary": {"checks": int(summary[0].group(1)), "failures": int(summary[0].group(2))} if len(summary) == 1 else None,
                "runtime_files_after": {k: sha256_file(os.path.join(runtime["tree"], v["manifest_path"])) for k, v in pin.items()}})
    return rec


def judge_probe(rec):
    pin = LOCK["host_experimental"]["tpidrro_emulation"]["images"]
    patched = LOCK["host_experimental"]["tpidrro_emulation"]["patched_sources"]
    checks = rec.get("checks", [])
    return {"compiled_without_warnings": rec["compile"]["exit"] == 0 and rec["compile"]["warnings"] == 0,
            "exit_0": rec.get("exit") == 0 and rec.get("timed_out") is False,
            "every_expected_check_in_order": [c["name"] for c in checks] == [n for n, _ in PROBE_CHECKS],
            "every_check_wants_what_this_harness_expects": [c["want"] for c in checks] == [w for _, w in PROBE_CHECKS],
            "every_check_held": bool(checks) and all(c["ok"] and c["got"] == c["want"] for c in checks),
            "limits_observed_as_documented": [(l["name"], l["observed"]) for l in rec.get("limits", [])] == PROBE_LIMITS,
            "summary_counts_every_check": rec.get("summary") == {"checks": len(PROBE_CHECKS), "failures": 0},
            "runtime_files_unchanged_after": rec.get("runtime_files_after") == {k: v["sha256"] for k, v in pin.items()},
            "compiled_the_patched_sources": {k: rec.get("sources", {}).get(k, {}).get("sha256") for k in patched} == patched}


# ---- the run ------------------------------------------------------------------------------------
def new_dir(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    os.mkdir(path)  # an existing directory is refused here: a run never reuses one
    return path


def judge_acceptance(rec, marker, binding):
    checks = {
        "exit_0": rec["exit"] == 0 and not rec["timed_out"],
        "marker_nonce": marker.get("ok") is True,
        "worker_42": marker.get("worker") == 42,
        "other_thread": marker.get("other_thread") is True and marker.get("main_tid") != marker.get("worker_tid"),
        "worker_stop_seen_two_tasks": len(rec["stops"].get("worker", {}).get("tasks", [])) >= 2,
        "maps_captured": "ready" in rec["stops"],
        "no_binding_problems": binding is not None and not binding["problems"],
        "dyld_sim_mapped_from_receipt": binding is not None and any(
            f["kind"] == "runtime" and f["ok"] and f["manifest_path"].endswith("RuntimeRoot/usr/lib/dyld_sim")
            for f in binding["mapped_files"]),
        "libsystem_mapped_from_receipt": binding is not None and any(
            f["kind"] == "runtime" and f["ok"] and f["manifest_path"].endswith("RuntimeRoot/usr/lib/libSystem.B.dylib")
            for f in binding["mapped_files"]),
        "host_libraries_mapped_from_build": binding is not None and {
            f["prefix_path"] for f in binding["mapped_files"] if f["kind"] == "prefix" and f["ok"]} >= set(HOST_FILES),
        "every_image_bound": binding is not None and binding["images"] and all(b["ok"] for b in binding["images"]),
    }
    return checks


def execution(run, name, label, build, runtime, fixture, observe, expect, profile, env_change=None, omit=(),
              gdb=None, emulation="off", args=()):
    """One execution in its own directory, prefix and darlingserver, under the named host profile
    and TPIDRRO emulation mode; with gdb, under gdb (execute_under_gdb) instead."""
    exec_dir = new_dir(os.path.join(run, name))
    prefix, files = make_prefix(exec_dir, build, fixture["path"], omit)
    nonce = secrets.token_hex(8)
    change = dict(profile_env(profile), **emulation_env(emulation))
    change.update(env_change or {})
    deadline = LOCK["limits"]["deadline_seconds"]
    with Server(exec_dir, build, prefix) as server:
        if gdb is None:
            rec = execute(exec_dir, build, prefix, runtime, nonce, observe, deadline, change, args)
        else:
            rec = execute_under_gdb(exec_dir, build, prefix, runtime, nonce, deadline, gdb, change, args)
    outputs = [os.path.join(exec_dir, n) for n in ("stdout.log", "stderr.log", "gdb.out")]
    diagnostics = read_capped(os.path.join(exec_dir, "stderr.log")) + read_capped(os.path.join(exec_dir, "gdb.out"))
    rec.update({"name": name, "label": label, "fixture": fixture["name"], "fixture_sha256": fixture["info"]["sha256"],
                "fixture_args": list(args), "prefix": prefix, "prefix_files": files, "omitted": list(omit),
                "server": server.record, "expect": expect, "host_profile": profile, "tpidrro_emulation": emulation,
                "marker": parse_marker(rec["stdout_lines"], nonce),
                "tls_marker": parse_tls_marker(rec["stdout_lines"], nonce),
                "unimplemented_called": unimplemented_calls(outputs),
                "profile_announced": LOCK["host_profiles"]["experimental-darwin23"]["announcement"] in diagnostics,
                "emulation": parse_emulation(diagnostics)})
    return rec


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--build-label", required=True)
    r.add_argument("--host-profile", required=True, choices=PROFILES)
    r.add_argument("--tpidrro-emulation", required=True, choices=EMULATION_MODES)
    r.add_argument("--native-build", required=True, help="the native-build folder: the compiler lane's root")
    args = ap.parse_args()
    selected, emulation = args.host_profile, args.tpidrro_emulation
    emulated = emulation != "off"
    profiles = LOCK["host_profiles"]

    private = os.environ.get("ARM_HELLO_PRIVATE", LOCK["private"])
    run = new_dir(os.path.join(private, "exec", time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + "-" + secrets.token_hex(3)))
    result = {"schema": 3, "kind": "arm-hello-execution", "started_utc": utc_now(), "run": run,
              "scope": "libc/pthread loader bring-up of C fixtures under host profile %s and TPIDRRO emulation %s; "
                       "no Foundation, XPC, graphics or UI code is linked or called by the fixtures" % (selected, emulation),
              "claims": "A pass means only that these fixtures ran as checked below, under the named host profile and "
                        "TPIDRRO emulation mode on the recorded Linux host. It qualifies no runtime, Foundation, UI, "
                        "graphics or app behaviour, and is not native CPU or kernel parity. Advertising a host "
                        "version is not a passed ABI or functional gate, and emulating TPIDRRO_EL0 at three pinned "
                        "loads is not TPIDRRO_EL0 support; its counts and times are measurements, not a performance "
                        "claim. The emulation's binding authenticates the current pinned files and refuses for good "
                        "after an observed change; it cannot tell the genuine file mapped again over exactly a bound "
                        "range between two lookups (tpidrro_emulation.definition.binding_limits), and forked children "
                        "and threads mldr did not start never emulate."}
    out = os.path.join(run, "result.json")
    try:
        result["tool"] = tool_identity()
        result["reused_files"] = check_reused_files()
        build = verify_build(private, args.build_label)
        result["build"] = build
        result["host_profile"] = {"selected": selected, "definition": profiles[selected],
                                  "selected_kern_osrelease": profiles[selected]["kern_osrelease"],
                                  "default": dict(profiles["default"], **default_release(build)),
                                  "linux_host": linux_host(), "statement": profiles["statement"],
                                  "gate": profiles["gate"]}
        result["tpidrro_emulation"] = {"selected": emulation, "experimental": emulated,
                                       "statement": LOCK["host_experimental"]["statement"],
                                       "definition": LOCK["host_experimental"]["tpidrro_emulation"]}
        result["launch_environment"] = LOCK["launch_environment"]
        result["host_abi"] = verify_host_abi(build)
        gdb = gdb_identity()
        runtime = verify_runtime(run)
        result["runtime"] = {k: v for k, v in runtime.items() if k != "manifest"}
        result["runtime"]["manifest_entries"] = len(runtime["manifest"])
        native = os.path.realpath(args.native_build)
        result["compiler_lane"] = dict(verify_lane(native), root=native)
        base = build_fixture(native, run, "hello", None)
        mutant = build_fixture(native, run, "hello-43", 43)
        result["fixtures"] = {"hello": base, "hello-43": mutant}
        if emulated:
            result["fixtures"]["tls"] = tls = build_fixture(native, run, "tls", None, "tls.c")
            result["fixtures"]["fault"] = fault = build_fixture(native, run, "fault", None, "fault.c")
        macos_path = os.path.join(run, "hello-macos")
        relabel_platform(base["path"], macos_path, 1)
        macos = {"name": "hello-macos", "path": macos_path, "info": describe_fixture(macos_path)}
        try:
            require_runnable(macos["info"])
            macos["preflight"] = "accepted"
        except Refused as e:
            macos["preflight"] = "refused: %s" % e
        result["fixtures"]["hello-macos"] = macos
    except Refused as e:
        result.update(refused=str(e), verdict={"pass": False}, finished_utc=utc_now())
        with open(out, "x") as f:
            json.dump(result, f, indent=1, sort_keys=True)
        print(json.dumps({"refused": str(e), "result": out}))
        return 2

    hash_cache, execs, maps_texts = {}, {}, {}
    unknown = "experimental-darwin24"  # a profile name mldr must refuse
    unknown_mode = EMULATION + "-2"  # an emulation mode name mldr must refuse
    plan = [dict(name="a1", fixture=base, observe=True, expect="accept"),
            dict(name="a2", fixture=base, observe=True, expect="accept"),
            dict(name="m43", fixture=mutant, expect="mutant")]
    if emulated:
        plan += [dict(name="t1", fixture=tls, observe=True, expect="tls"),
                 dict(name="c-noemu", fixture=base, expect="reject", emulation="off"),
                 dict(name="c-noemu-gdb", fixture=base, expect="reject", emulation="off", gdb=gdb),
                 dict(name="c-badmode", fixture=base, expect="reject", emulation=unknown_mode)]
        plan += [dict(name="c-" + mode, fixture=fault, expect="reject",
                      args=(mode,) if image is None else (mode, fault_argument(image)))
                 for mode, _reason, image in FAULT_CONTROLS]
    plan += [dict(name="c-darwin20", fixture=base, expect="reject", profile="default"),
             dict(name="c-darwin20-gdb", fixture=base, expect="reject", profile="default", gdb=gdb),
             dict(name="c-badprofile", fixture=base, expect="reject", profile=unknown),
             dict(name="c-noroot", fixture=base, expect="reject", env_change={"DYLD_ROOT_PATH": None}),
             dict(name="c-nopthr", fixture=base, expect="reject", omit=("usr/lib/system/libsystem_pthread.dylib",)),
             dict(name="c-macos", fixture=macos, expect="reject")]
    if emulated:
        plan.append(dict(name="k-nosimroot", fixture=base, expect="known-gap", env_change={"IPHONE_SIMULATOR_ROOT": None}))
    for step in plan:
        name, observe = step["name"], step.get("observe", False)
        profile, mode = step.get("profile", selected), step.get("emulation", emulation)
        rec = execution(run, name, args.build_label, build, runtime, step["fixture"], observe, step["expect"], profile,
                        step.get("env_change"), step.get("omit", ()), step.get("gdb"), mode, step.get("args", ()))
        if observe and "ready" in rec["stops"]:
            with open(rec["stops"]["ready"]["maps"]) as f:
                maps_text = f.read()
            images, count = parse_images(rec["stdout_lines"])
            rec["images_reported"] = count
            rec["binding"] = bind(maps_text, images, rec["prefix"], runtime, rec["prefix_files"], hash_cache)
            rec["host_dyld_main_thread"] = host_dyld_main_thread(build, maps_text, rec["prefix"])
            maps_texts[name] = maps_text
        copy = os.path.join(rec["prefix"], FILE_COPY)
        if os.path.isfile(copy):
            rec["file_copy"] = {"path": copy, "sha256": sha256_file(copy)}
        execs[name] = rec
        print(json.dumps({"execution": name, "host_profile": profile, "tpidrro_emulation": mode, "exit": rec["exit"],
                          "timed_out": rec["timed_out"], "marker": rec["marker"], "seconds": rec["seconds"],
                          "emulation_summary": rec["emulation"]["summary"],
                          "declined": [d["reason"] for d in rec["emulation"]["declined"]],
                          "unimplemented_called": rec["unimplemented_called"]}), flush=True)
    result["executions"] = execs
    if emulated:
        result["native_probe"] = probe = native_probe(run, build, runtime)
        print(json.dumps({"native_probe": probe["dir"], "exit": probe.get("exit"), "summary": probe.get("summary")}),
              flush=True)

    release = profiles[selected]["kern_osrelease"]
    announced = selected != "default"  # the profile's stderr line appears exactly when one is selected

    def profile_checks(rec):
        return {"osrelease_is_profile_release": rec["marker"].get("osrelease") == release,
                "profile_announcement_as_selected": rec["profile_announced"] is announced,
                "no_unimplemented_call": not rec["unimplemented_called"]}

    def emulation_checks(rec, status):
        """The emulation as selected: off leaves no line at all; on, mldr prebound every pinned
        site, the process exits through sys_exit with status, every fault was emulated at a
        prebound site, and each counted thread had one Darwin thread and its own TSD base.
        Observed executions also bind the prebound mappings to the live maps and the files' hashes,
        and the main thread's Darwin thread to host dyld's _main_thread."""
        e, s = rec["emulation"], rec["emulation"]["summary"]
        if not emulated:
            return {"no_emulation_lines": not e["any_line"]}
        checks = {"emulation_announced": e["announced"],
                  "emulation_summary": e["summaries"] == 1 and s["status"] == status,
                  "emulation_none_declined": s is not None and s["declined"] == 0 and not e["declined"],
                  "emulation_threads_tracked": s is not None and s["untracked"] == 0 and s["threads"] == len(e["threads"]),
                  "emulation_counts_add_up": s is not None and s["hits"] == sum(s["sites"].values())
                  and all(sum(t["sites"][k] for t in e["threads"]) == v for k, v in s["sites"].items()),
                  "emulation_thread_bases_nonzero": bool(e["threads"]) and all(t["tsd"] != 0 for t in e["threads"]),
                  "hits_at_prebound_sites": hits_at_prebound_sites(e),
                  "one_darwin_thread_and_own_tsd_per_native_thread": identities_consistent(e)}
        checks.update(judge_prebinding(e, runtime, maps_texts.get(rec["name"]), rec.get("binding")))
        if rec.get("observe"):
            main = [r for r in e["hits"] + e["threads"] if r["tid"] == rec["pid"]]
            checks["maps_captured"] = rec["name"] in maps_texts
            checks["main_thread_is_host_dyld_main_thread"] = bool(main) and rec.get("host_dyld_main_thread") is not None \
                and all(r["thread"] == rec["host_dyld_main_thread"] for r in main)
        return checks

    def no_marker(rec):
        return not any(MARKER.match(l) or TLS_MARKER.match(l) or FAULT_MARKER.match(l) for l in rec["stdout_lines"])

    def killed_by(rec, sig):
        return rec["exit"] == -sig and not rec["timed_out"]

    checks = {}
    for name in ("a1", "a2"):
        checks[name] = judge_acceptance(execs[name], execs[name]["marker"], execs[name].get("binding"))
        checks[name].update(profile_checks(execs[name]))
        checks[name].update(emulation_checks(execs[name], 0))
    m = execs["m43"]
    checks["m43"] = {
        "exit_1": m["exit"] == 1 and not m["timed_out"],
        "marker_nonce": m["marker"].get("ok") is True,
        "worker_43": m["marker"].get("worker") == 43,
        "code_differs_only_in_worker_result": base["code"]["exit"] == 0 and mutant["code"]["exit"] == 0
        and mutation_only_in_worker_result(base["code"]["lines"], mutant["code"]["lines"]),
    }
    checks["m43"].update(profile_checks(m))
    checks["m43"].update(emulation_checks(m, 1))
    result["mutation"] = {"code_difference": code_difference(base["code"]["lines"], mutant["code"]["lines"])}
    if emulated:
        t = execs["t1"]
        checks["t1"] = judge_tls(t, maps_texts.get("t1", ""), t.get("host_dyld_main_thread"))
        checks["t1"].update(no_unimplemented_call=not t["unimplemented_called"],
                            profile_announcement_as_selected=t["profile_announced"] is announced)
        checks["t1"].update(emulation_checks(t, 0))
        c = execs["c-noemu"]
        checks["c-noemu"] = {"killed_by_sigsegv": killed_by(c, signal.SIGSEGV), "no_marker": no_marker(c),
                             "no_emulation_lines": not c["emulation"]["any_line"]}
        g = execs["c-noemu-gdb"]
        g["fault"], checks["c-noemu-gdb"] = judge_unemulated(g["stop"], runtime)
        checks["c-noemu-gdb"].update(no_marker=no_marker(g), not_timed_out=not g["timed_out"],
                                     no_emulation_lines=not g["emulation"]["any_line"])
        c = execs["c-badmode"]
        checks["c-badmode"] = {"mldr_exit_1": c["exit"] == 1 and not c["timed_out"], "no_marker": no_marker(c),
                               "reason_seen": "Unknown TPIDRRO emulation mode '%s'" % unknown_mode in c["stderr_tail"],
                               "no_emulation_lines": not c["emulation"]["any_line"]}
        for mode, reason, _image in FAULT_CONTROLS:
            checks["c-" + mode] = judge_fault(execs["c-" + mode], mode, reason, runtime)
            checks["c-" + mode]["no_marker"] = no_marker(execs["c-" + mode])
        checks["p-native"] = judge_probe(result["native_probe"])
        c = execs["k-nosimroot"]
        checks["k-nosimroot"] = {"killed_by_sigsegv": killed_by(c, signal.SIGSEGV), "no_marker": no_marker(c),
                                 "declined_once_at_null_address": [(d["reason"], d["addr"]) for d in c["emulation"]["declined"]]
                                 == [("no_pinned_site", 0)]}
    # the default profile: the unchanged runtime refuses this host identity at its own check
    c = execs["c-darwin20"]
    checks["c-darwin20"] = {"killed_by_sigtrap": killed_by(c, signal.SIGTRAP), "no_marker": no_marker(c),
                            "no_profile_announcement": c["profile_announced"] is False}
    g = execs["c-darwin20-gdb"]
    g["trap"], checks["c-darwin20-gdb"] = judge_trap(g["stop"], runtime)
    checks["c-darwin20-gdb"].update(no_marker=no_marker(g), not_timed_out=not g["timed_out"])
    c = execs["c-badprofile"]
    checks["c-badprofile"] = {"mldr_exit_1": c["exit"] == 1 and not c["timed_out"], "no_marker": no_marker(c),
                              "reason_seen": "Unknown host profile '%s'" % unknown in c["stderr_tail"]}
    for name, needle in (("c-noroot", "DYLD_ROOT_PATH not set"), ("c-nopthr", "libsystem_pthread.dylib"),
                         ("c-macos", None)):
        c = execs[name]
        checks[name] = {"nonzero_exit": c["exit"] != 0, "no_marker": no_marker(c),
                        "reason_seen": needle is None or needle in c["stderr_tail"] + "\n".join(c["stdout_lines"])}
    checks["c-macos"]["preflight_refused"] = macos["preflight"].startswith("refused")
    # stale evidence: one acceptance run's output never satisfies the other's nonce
    checks["stale"] = {"a1_output_rejected_for_a2_nonce": parse_marker(execs["a1"]["stdout_lines"], execs["a2"]["nonce"])["ok"] is False,
                       "a2_output_rejected_for_a1_nonce": parse_marker(execs["a2"]["stdout_lines"], execs["a1"]["nonce"])["ok"] is False}
    result["measurements"] = {
        "statement": "Counts and times the emulation wrote at exit and wall-clock seconds per execution, as measured "
                     "on this host; not a performance claim and not native parity. emulate_ticks counts CNTVCT_EL0 "
                     "ticks inside the handler's checks for faults it emulated, from entry to the decision; signal "
                     "delivery and return are not in it.",
        "executions": {n: {"seconds": e["seconds"], "exit": e["exit"], "emulation_summary": e["emulation"]["summary"],
                           "emulation_threads": e["emulation"]["threads"], "declined": e["emulation"]["declined"]}
                       for n, e in execs.items()}}
    failed = sorted("%s.%s" % (g, k) for g, cs in checks.items() for k, v in cs.items() if v is not True)
    result.update(checks=checks, verdict={"pass": not failed, "failed": failed}, finished_utc=utc_now())
    with open(out, "x") as f:
        json.dump(result, f, indent=1, sort_keys=True)
    print(json.dumps({"pass": not failed, "failed": failed, "result": out}))
    return 0 if not failed else 1

CORE_TOOLCHAIN = os.path.join(LOCK["private"], "toolchain", "%s-%s" % (CORE["swift"]["directory"], CORE["swift"]["sha256"][:12]))

if __name__ == "__main__":
    sys.exit(main())
