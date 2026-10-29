#!/usr/bin/env python3
"""Run the arm-hello pthread fixture on Linux ARM: Darling's mldr and host dyld hand over to Apple's
dyld_sim, which loads the pinned iOS 26.5 runtime closure. Unprivileged throughout.

    python3 -I hello.py run --build-label L --host-profile {default,experimental-darwin23}

The host profile is the Darwin identity Darling reports (hello.lock.json host_profiles); the machine
is Linux, and the result records it. default answers kern.osrelease with 20.6.0, which the runtime's
minimum-host check refuses. experimental-darwin23 is opt-in: it answers 23.0.0 and implements
nothing of Darwin 23, so a run under it is never more than a run under that advertisement.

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
import struct
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
BOOTSTRAP = os.path.join(REPO, "runtime", "arm-bootstrap")
NATIVE = os.path.join(REPO, "native-build")
sys.path.insert(0, BOOTSTRAP)
import macho  # noqa: E402  arm-bootstrap's Mach-O reader

with open(os.path.join(HERE, "hello.lock.json")) as f:
    LOCK = json.load(f)
with open(os.path.join(BOOTSTRAP, "inputs.lock.json")) as f:
    CORE = json.load(f)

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
PROFILE_VARIABLE = "__mldr_host_profile"
PROFILES = ("default", "experimental-darwin23")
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
info registers pc x0
info proc mappings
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


def verify_lane():
    """The native-build compiler lane, by the tree digests its lock pins."""
    lane = LOCK["compiler"]
    lock = read_json(os.path.join(NATIVE, "inputs.lock.json"))
    setup = load_module("native_build_setup", os.path.join(NATIVE, "setup-linux.py"))
    trees = {}
    for key, rel in lane["trees"].items():
        got = setup.tree_digest(os.path.join(lane["root"], rel))
        if got["sha256"] != lock[key]:
            raise Refused("compiler lane %s is %s, native-build pins %s" % (rel, got["sha256"], lock[key]))
        trees[key] = dict(got, path=rel)
    versions = {}
    for name, argv in (("clang", [lane_path("clang"), "--version"]), ("ld64", [lane_path("ld"), "-v"])):
        res = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        versions[name] = res.stdout.decode("utf-8", "replace").splitlines()[:2]
    return {"trees": trees, "versions": versions, "target": lane["target"]}


def lane_path(key):
    return os.path.join(LOCK["compiler"]["root"], LOCK["compiler"][key])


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


def build_fixture(run, name, worker_result):
    lane = LOCK["compiler"]
    src = os.path.join(HERE, "fixtures", "hello.c")
    obj, out = os.path.join(run, name + ".o"), os.path.join(run, name)
    defines = [] if worker_result is None else ["-DHELLO_WORKER_RESULT=%d" % worker_result]
    compile_argv = limits() + [lane_path("clang"), "-target", lane["target"], "-isysroot", lane_path("sdk"), "-O2"] + \
        defines + ["-c", src, "-o", obj]
    link_argv = limits() + [lane_path("ld"), "-arch", "arm64", "-platform_version", "ios-simulator",
                            lane["deployment_target"], lane["sdk_version"], "-syslibroot", lane_path("sdk"),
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
        self.log = open(os.path.join(self.exec_dir, "server.log"), "xb")
        self.proc = subprocess.Popen(self.argv, stdin=subprocess.DEVNULL, stdout=self.log, stderr=subprocess.STDOUT,
                                     start_new_session=True)
        deadline = time.monotonic() + 15
        while not os.path.exists(os.path.join(self.prefix, SOCKET)):
            if self.proc.poll() is not None or time.monotonic() > deadline:
                self.stop()
                raise Refused("darlingserver did not create its socket (exit %s)" % self.proc.returncode)
            time.sleep(0.05)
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
        self.record = {"argv": self.argv, "pid": self.proc.pid, "status_after_stop": self.stop(),
                       "log": os.path.join(self.exec_dir, "server.log")}
        return False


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


def base_env(prefix, runtime, env_change):
    env = {"DYLD_ROOT_PATH": SYSTEM_ROOT + runtime["runtime_root"],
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


def execute(exec_dir, build, prefix, runtime, nonce, observe, deadline_s, env_change=None):
    env = base_env(prefix, runtime, env_change)
    argv = limits() + [build["artifacts"][MLDR]["path"], os.path.join(prefix, "bin", "hello"), nonce] + \
        (["observe"] if observe else [])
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


def execute_under_gdb(exec_dir, build, prefix, runtime, nonce, deadline_s, gdb, env_change):
    """mldr and the fixture under gdb in batch mode: where the first fatal signal stops it, x0
    there, and gdb's view of the mappings. The output is gdb.out."""
    env = base_env(prefix, runtime, env_change)
    cmds = os.path.join(exec_dir, "gdb.cmds")
    with open(cmds, "x") as f:
        f.write(GDB_COMMANDS)
    argv = limits() + [gdb["path"], "-nx", "-batch", "-x", cmds, "--args", build["artifacts"][MLDR]["path"],
                       os.path.join(prefix, "bin", "hello"), nonce]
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
    """The signal gdb stopped on, pc and x0 there, and 'info proc mappings' (file-backed only)."""
    sig = re.search(r"^Program received signal (SIG[A-Z0-9]+)", text, re.M)
    pc = re.search(r"^pc\s+0x([0-9a-f]+)", text, re.M)
    x0 = re.search(r"^x0\s+0x([0-9a-f]+)", text, re.M)
    maps = [{"start": int(m.group(1), 16), "end": int(m.group(2), 16), "offset": int(m.group(4), 16),
             "perms": m.group(5), "path": m.group(6)} for m in GDB_MAPPING.finditer(text)]
    return {"signal": sig.group(1) if sig else None, "pc": int(pc.group(1), 16) if pc else None,
            "x0": int(x0.group(1), 16) if x0 else None, "mappings": maps}


def judge_trap(stop, runtime):
    """Whether a stop is the runtime's own minimum-host trap as hello.lock.json measured it: SIGTRAP
    in the pinned libsystem_sim_kernel.dylib at the brk #1, with the major the check parsed from
    kern.osrelease in x0 equal to the default release's."""
    gate = LOCK["host_profiles"]["gate"]
    want_path = os.path.join(runtime["tree"], gate["manifest_path"])
    rec = {"signal": stop["signal"], "pc": stop["pc"], "x0": stop["x0"]}
    at = [m for m in stop["mappings"] if stop["pc"] is not None and m["start"] <= stop["pc"] < m["end"]]
    if at and os.path.isfile(at[0]["path"]):
        offset = stop["pc"] - at[0]["start"] + at[0]["offset"]
        with open(at[0]["path"], "rb") as f:
            f.seek(offset)
            word = f.read(4)
        rec.update(file=at[0]["path"], file_offset=offset, file_sha256=sha256_file(at[0]["path"]),
                   instruction=word[::-1].hex())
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
              gdb=None):
    """One execution in its own directory, prefix and darlingserver, under the named host profile;
    with gdb, under gdb (execute_under_gdb) instead."""
    exec_dir = new_dir(os.path.join(run, name))
    prefix, files = make_prefix(exec_dir, build, fixture["path"], omit)
    nonce = secrets.token_hex(8)
    change = dict(profile_env(profile), **(env_change or {}))
    deadline = LOCK["limits"]["deadline_seconds"]
    with Server(exec_dir, build, prefix) as server:
        if gdb is None:
            rec = execute(exec_dir, build, prefix, runtime, nonce, observe, deadline, change)
        else:
            rec = execute_under_gdb(exec_dir, build, prefix, runtime, nonce, deadline, gdb, change)
    outputs = [os.path.join(exec_dir, n) for n in ("stdout.log", "stderr.log", "gdb.out")]
    rec.update({"name": name, "label": label, "fixture": fixture["name"], "fixture_sha256": fixture["info"]["sha256"],
                "prefix": prefix, "prefix_files": files, "omitted": list(omit), "server": server.record,
                "expect": expect, "host_profile": profile, "marker": parse_marker(rec["stdout_lines"], nonce),
                "unimplemented_called": unimplemented_calls(outputs),
                "profile_announced": LOCK["host_profiles"]["experimental-darwin23"]["announcement"]
                in read_capped(os.path.join(exec_dir, "stderr.log")) + read_capped(os.path.join(exec_dir, "gdb.out"))})
    return rec


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--build-label", required=True)
    r.add_argument("--host-profile", required=True, choices=PROFILES)
    args = ap.parse_args()
    selected = args.host_profile
    profiles = LOCK["host_profiles"]

    private = os.environ.get("ARM_HELLO_PRIVATE", LOCK["private"])
    run = new_dir(os.path.join(private, "exec", time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + "-" + secrets.token_hex(3)))
    result = {"schema": 2, "kind": "arm-hello-execution", "started_utc": utc_now(), "run": run,
              "scope": "libc/pthread loader bring-up of one C fixture under host profile %s; no Foundation, XPC, "
                       "graphics or UI code is linked or called by the fixture" % selected,
              "claims": "A pass means only that this fixture ran as checked below, under the named host profile on "
                        "the recorded Linux host. It qualifies no runtime, Foundation, UI, graphics or Demoapp "
                        "behaviour, and advertising a host version is not a passed ABI or functional gate."}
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
        result["host_abi"] = verify_host_abi(build)
        gdb = gdb_identity()
        runtime = verify_runtime(run)
        result["runtime"] = {k: v for k, v in runtime.items() if k != "manifest"}
        result["runtime"]["manifest_entries"] = len(runtime["manifest"])
        result["compiler_lane"] = verify_lane()
        base = build_fixture(run, "hello", None)
        mutant = build_fixture(run, "hello-43", 43)
        result["fixtures"] = {"hello": base, "hello-43": mutant}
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

    hash_cache, execs = {}, {}
    unknown = "experimental-darwin24"  # a profile name mldr must refuse
    plan = [("a1", base, True, "accept", selected, None, (), None),
            ("a2", base, True, "accept", selected, None, (), None),
            ("m43", mutant, False, "mutant", selected, None, (), None),
            ("c-darwin20", base, False, "reject", "default", None, (), None),
            ("c-darwin20-gdb", base, False, "reject", "default", None, (), gdb),
            ("c-badprofile", base, False, "reject", unknown, None, (), None),
            ("c-noroot", base, False, "reject", selected, {"DYLD_ROOT_PATH": None}, (), None),
            ("c-nopthr", base, False, "reject", selected, None, ("usr/lib/system/libsystem_pthread.dylib",), None),
            ("c-macos", macos, False, "reject", selected, None, (), None)]
    for name, fixture, observe, expect, profile, env_change, omit, tracer in plan:
        rec = execution(run, name, args.build_label, build, runtime, fixture, observe, expect, profile, env_change,
                        omit, tracer)
        if observe and "ready" in rec["stops"]:
            with open(rec["stops"]["ready"]["maps"]) as f:
                images, count = parse_images(rec["stdout_lines"])
                rec["images_reported"] = count
                rec["binding"] = bind(f.read(), images, rec["prefix"], runtime, rec["prefix_files"], hash_cache)
        execs[name] = rec
        print(json.dumps({"execution": name, "host_profile": profile, "exit": rec["exit"],
                          "timed_out": rec["timed_out"], "marker": rec["marker"], "seconds": rec["seconds"],
                          "unimplemented_called": rec["unimplemented_called"]}), flush=True)
    result["executions"] = execs

    release = profiles[selected]["kern_osrelease"]
    announced = selected != "default"  # the profile's stderr line appears exactly when one is selected

    def profile_checks(rec):
        return {"osrelease_is_profile_release": rec["marker"].get("osrelease") == release,
                "profile_announcement_as_selected": rec["profile_announced"] is announced,
                "no_unimplemented_call": not rec["unimplemented_called"]}

    def no_marker(rec):
        return not any(MARKER.match(l) for l in rec["stdout_lines"])

    checks = {}
    for name in ("a1", "a2"):
        checks[name] = judge_acceptance(execs[name], execs[name]["marker"], execs[name].get("binding"))
        checks[name].update(profile_checks(execs[name]))
    m = execs["m43"]
    checks["m43"] = {
        "exit_1": m["exit"] == 1 and not m["timed_out"],
        "marker_nonce": m["marker"].get("ok") is True,
        "worker_43": m["marker"].get("worker") == 43,
        "code_differs_only_in_worker_result": base["code"]["exit"] == 0 and mutant["code"]["exit"] == 0
        and mutation_only_in_worker_result(base["code"]["lines"], mutant["code"]["lines"]),
    }
    checks["m43"].update(profile_checks(m))
    result["mutation"] = {"code_difference": code_difference(base["code"]["lines"], mutant["code"]["lines"])}
    # the default profile: the unchanged runtime refuses this host identity at its own check
    c = execs["c-darwin20"]
    checks["c-darwin20"] = {"killed_by_sigtrap": c["exit"] == -signal.SIGTRAP and not c["timed_out"],
                            "no_marker": no_marker(c), "no_profile_announcement": c["profile_announced"] is False}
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
    failed = sorted("%s.%s" % (g, k) for g, cs in checks.items() for k, v in cs.items() if v is not True)
    result.update(checks=checks, verdict={"pass": not failed, "failed": failed}, finished_utc=utc_now())
    with open(out, "x") as f:
        json.dump(result, f, indent=1, sort_keys=True)
    print(json.dumps({"pass": not failed, "failed": failed, "result": out}))
    return 0 if not failed else 1


CORE_TOOLCHAIN = os.path.join(LOCK["private"], "toolchain", "%s-%s" % (CORE["swift"]["directory"], CORE["swift"]["sha256"][:12]))

if __name__ == "__main__":
    sys.exit(main())
