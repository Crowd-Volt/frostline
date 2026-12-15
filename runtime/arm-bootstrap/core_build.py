#!/usr/bin/env python3
"""Linux ARM build of the Darling ARM64 fork's core host components.

Builds only what the simulator host boundary needs: mldr, darlingserver,
dyld (system_loader) and libsystem_kernel/platform/pthread. This proves
compilation and linking only; nothing built here is executed.

  core_build.py nested                                 fetch pinned nested submodules into private mirrors
  core_build.py source    --label L [--patched]        fresh source tree from the pinned cache and mirrors
  core_build.py toolchain                              fetch and verify the pinned Swift/Clang toolchain
  core_build.py deps                                   fetch and privately extract pinned host packages
  core_build.py configure --label L [--with-deps]      fresh build tree, CMake COMPONENTS=core
  core_build.py build     --label L [--target T ...]   build the core targets
  core_build.py inspect   --label L                    describe the produced artifacts

Every step writes runs/<label>/<step>.json with commands, exit status, time
and input hashes; build and configure output goes to runs/<label>/*.log.
Commands run with taskset -c 2,3, ninja -j2 and an address-space limit.
"""
import argparse
import datetime
import hashlib
import json
import os
import shutil
import subprocess
import sys
import re
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import macho  # noqa: E402

with open(os.path.join(HERE, "inputs.lock.json")) as _f:
    LOCK = json.load(_f)
PRIVATE = os.environ.get("ARM_BOOTSTRAP_PRIVATE")
FORK = "fork"   # the fork clone inside the work folder (canon/darling/base_replay.py fetch makes it there)
CPUS = LOCK["limits"]["cpus"]
AS_BYTES = LOCK["limits"]["address_space_bytes"]
JOBS = LOCK["limits"]["jobs"]
LIMIT = ["taskset", "-c", CPUS, "prlimit", "--as=%d" % AS_BYTES, "--", "nice", "-n", "10"]


def work():
    """The work folder the user named (ARM_BOOTSTRAP_PRIVATE); there is no default."""
    if not PRIVATE:
        raise SystemExit("set ARM_BOOTSTRAP_PRIVATE to the core build's work folder: a folder outside the repository that holds "
                         "the fork clone (fork/), the nested mirrors, the toolchain, the host packages and the source and build "
                         "trees. Everything in it is fetched by the pins in inputs.lock.json.")
    return PRIVATE


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def git_env():
    """git's environment for every fetch, clone and checkout here: no caller GIT_ variable and no system or global config.
    A host's global git-lfs filter (filter.lfs.required) smudged swift's *.dylib pointers into downloaded binaries on lab 3
    (12-15), so the checkout's bytes, and core_public.py's clean check, depended on the host; without config every host
    checks out the pinned tree's own blobs."""
    e = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    e.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", LC_ALL="C")
    return e


def git(*args, cwd=None):
    return subprocess.run(["git"] + list(args), cwd=cwd, check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, env=git_env()).stdout.decode().strip()


def tool_identity():
    ident = {"component": "runtime/arm-bootstrap", "path": HERE}
    try:
        ident["commit"] = git("rev-parse", "HEAD", cwd=HERE)
        ident["dirty"] = bool(git("status", "--porcelain", "--", ".", cwd=HERE))
    except subprocess.CalledProcessError as exc:
        ident["error"] = str(exc)
    return ident


def rundir(label):
    d = os.path.join(work(), "runs", label)
    os.makedirs(d, exist_ok=True)
    return d


def record(label, step, data):
    path = os.path.join(rundir(label), step + ".json")
    with open(path, "x") as f:
        json.dump(dict(data, step=step, label=label, tool=tool_identity(), recorded_utc=utc_now()), f,
                  indent=1, sort_keys=True)
        f.write("\n")
    return path


def fresh_log(label, step):
    """runs/<label>/<step>.log, created for this invocation only. A label that already has output for
    the step (its log, its record, or an older timestamped record) is refused here, before any command
    runs, so an earlier run's output can never be read as this run's result."""
    d = rundir(label)
    clash = sorted(n for n in os.listdir(d) if n in (step + ".log", step + ".json") or n.startswith(step + "-"))
    if clash:
        raise SystemExit("label %s already has %s output %s; use a fresh label" % (label, step, clash))
    return open(os.path.join(d, step + ".log"), "xb")


def run_logged(cmd, logf, env=None, cwd=None, limited=True):
    """Run one command, appending its output to this invocation's open log."""
    full = (LIMIT + cmd) if limited else cmd
    t0 = time.time()
    logf.write(("\n$ %s\n" % " ".join(full)).encode())
    logf.flush()
    rc = subprocess.run(full, stdout=logf, stderr=subprocess.STDOUT, env=env, cwd=cwd).returncode
    logf.flush()
    return {"argv": full, "exit": rc, "seconds": round(time.time() - t0, 1), "log": logf.name}


# ---- source -------------------------------------------------------------------
def cache_checkouts(cache):
    """Every directory below the cache's top that is a git checkout of its own (holds .git), not descending into one: the
    submodules as they sit on disk, whatever .gitmodules says."""
    found = []
    for root, dirs, files in os.walk(cache):
        if root != cache and (".git" in dirs or ".git" in files):
            found.append(os.path.relpath(root, cache))
            dirs[:] = []
            continue
        dirs[:] = sorted(d for d in dirs if d != ".git")
    return sorted(found)


def step_source(args):
    pin = LOCK["darling"]
    cache = args.fork or os.path.join(work(), FORK)
    dest = os.path.join(work(), "src", "darling-" + args.label)
    if os.path.exists(dest):
        raise SystemExit("source tree exists: %s" % dest)
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    git("clone", "-q", "--no-local", "--no-checkout", cache, dest)
    git("-c", "advice.detachedHead=false", "checkout", "-q", "--detach", pin["commit"], cwd=dest)
    head, tree = git("rev-parse", "HEAD", cwd=dest), git("rev-parse", "HEAD^{tree}", cwd=dest)
    if (head, tree) != (pin["commit"], pin["tree"]):
        raise SystemExit("superproject identity mismatch: %s %s" % (head, tree))
    gitlinks = []
    for line in git("ls-tree", "-r", "HEAD", cwd=dest).splitlines():
        meta, path = line.split("\t", 1)
        mode, kind, sha = meta.split()
        if kind == "commit":
            gitlinks.append((path, sha))
    present, absent = [], []
    for path, sha in gitlinks:
        src = os.path.join(cache, path)
        if not os.path.exists(os.path.join(src, ".git")):
            absent.append(path)
            continue
        target = os.path.join(dest, path)
        if os.path.isdir(target):
            os.rmdir(target)  # empty gitlink placeholder from the checkout
        git("clone", "-q", "--no-local", "--no-checkout", src, target)
        git("-c", "advice.detachedHead=false", "checkout", "-q", "--detach", sha, cwd=target)
        if git("rev-parse", "HEAD", cwd=target) != sha:
            raise SystemExit("submodule %s not at %s" % (path, sha))
        present.append({"path": path, "sha": sha})
    fetched = {p["path"] for p in present}
    missing = [p for p in pin["submodules_required"] if p not in fetched]
    if missing:
        raise SystemExit("required submodules not fetched in the cache: %s (a public clone: canon/darling/base_replay.py "
                         "fetch --all)" % ", ".join(missing))
    linked = {path for path, _ in gitlinks}
    extra = [p for p in cache_checkouts(cache) if p not in linked]
    if extra:
        raise SystemExit("the cache holds checkouts at paths no gitlink of %s names (extra or moved submodules): %s"
                         % (pin["commit"][:12], ", ".join(extra)))
    nested, nested_absent = populate_nested(dest, cache, [p["path"] for p in present])
    applied = []
    if args.patched:
        for patch in LOCK["patches"]:
            pfile = os.path.join(HERE, patch["file"])
            if sha256_file(pfile) != patch["sha256"]:
                raise SystemExit("patch file hash mismatch: %s" % patch["file"])
            repo = os.path.join(dest, patch["repo"])
            git("apply", "--check", pfile, cwd=repo)
            git("apply", pfile, cwd=repo)
            diff = subprocess.run(["git", "diff"], cwd=repo, check=True, stdout=subprocess.PIPE, env=git_env()).stdout
            applied.append({"file": patch["file"], "sha256": patch["sha256"], "repo": patch["repo"],
                            "repo_head": git("rev-parse", "HEAD", cwd=repo),
                            "worktree_diff_sha256": hashlib.sha256(diff).hexdigest(),
                            "diffstat": git("diff", "--stat", cwd=repo)})
    out = record(args.label, "source", {
        "source_tree": dest, "cache": cache, "commit": head, "tree": tree,
        "gitlinks": len(gitlinks), "submodules": present, "absent_submodules": absent,
        "nested_submodules": nested, "absent_nested_submodules": nested_absent,
        "patches_applied": applied,
        "note": "the cache was read through git clone --no-local only; it is not modified"})
    print(json.dumps({"source": dest, "submodules": len(present), "absent": len(absent), "nested": len(nested),
                      "absent_nested": len(nested_absent), "record": out}))


def nested_mirror(pin):
    return os.path.join(work(), "cache", "nested", "%s-%s.git" % (os.path.basename(pin["path"]), pin["commit"][:12]))


def populate_nested(dest, cache, parents):
    """Check out submodules of submodules. A pinned one comes from its private mirror (see the
    nested step), anything else from the cache if the cache has it; the rest stay absent and
    are recorded."""
    pins = {(p["parent"], p["path"]): p for p in LOCK.get("nested_submodules", [])}
    present, absent, queue = [], [], list(parents)
    while queue:
        parent = queue.pop(0)
        for line in git("ls-tree", "-r", "HEAD", cwd=os.path.join(dest, parent)).splitlines():
            meta, path = line.split("\t", 1)
            mode, kind, sha = meta.split()
            if kind != "commit":
                continue
            key, pin = os.path.join(parent, path), pins.get((parent, path))
            if pin is not None:
                if pin["commit"] != sha:
                    raise SystemExit("nested submodule %s is at %s, lock pins %s" % (key, sha, pin["commit"]))
                src = nested_mirror(pin)
                if not os.path.exists(os.path.join(src, ".lab-receipt.json")):
                    raise SystemExit("nested mirror missing for %s; run the nested step" % key)
            else:
                src = os.path.join(cache, key)
                if not os.path.exists(os.path.join(src, ".git")):
                    absent.append({"path": key, "sha": sha})
                    continue
            target = os.path.join(dest, key)
            if os.path.isdir(target):
                os.rmdir(target)
            git("clone", "-q", "--no-local", "--no-checkout", src, target)
            git("-c", "advice.detachedHead=false", "checkout", "-q", "--detach", sha, cwd=target)
            if git("rev-parse", "HEAD", cwd=target) != sha:
                raise SystemExit("nested submodule %s not at %s" % (key, sha))
            present.append({"path": key, "sha": sha, "tree": git("rev-parse", "HEAD^{tree}", cwd=target),
                            "from": "pinned mirror" if pin else "cache"})
            queue.append(key)
    missing = [k for k in pins if os.path.join(*k) not in {p["path"] for p in present}]
    if missing:
        raise SystemExit("pinned nested submodules not reached: %s" % missing)
    return present, absent


def step_nested(args):
    """Fetch each pinned nested submodule commit into its own private bare mirror."""
    done = []
    for pin in LOCK.get("nested_submodules", []):
        mirror = nested_mirror(pin)
        receipt = os.path.join(mirror, ".lab-receipt.json")
        if os.path.exists(receipt):
            done.append({"mirror": mirror, "reused": True})
            continue
        if os.path.exists(mirror):
            raise SystemExit("incomplete mirror exists: %s" % mirror)
        staging = mirror + ".staging-%d" % os.getpid()
        os.makedirs(os.path.dirname(mirror), exist_ok=True)
        git("init", "-q", "--bare", staging)
        git("fetch", "-q", "--no-tags", "--depth=1", pin["url"], pin["commit"], cwd=staging)
        if git("cat-file", "-t", pin["commit"], cwd=staging) != "commit":
            raise SystemExit("fetched object is not the pinned commit")
        git("update-ref", "refs/heads/pinned", pin["commit"], cwd=staging)
        tree = git("rev-parse", pin["commit"] + "^{tree}", cwd=staging)
        with open(os.path.join(staging, ".lab-receipt.json"), "x") as f:
            json.dump({"url": pin["url"], "commit": pin["commit"], "tree": tree, "fetched_utc": utc_now(),
                       "tool": tool_identity()}, f, indent=1, sort_keys=True)
        os.rename(staging, mirror)
        done.append({"mirror": mirror, "commit": pin["commit"], "tree": tree})
    print(json.dumps({"nested": done}))


# ---- toolchain ------------------------------------------------------------------
def toolchain_dir():
    pin = LOCK["swift"]
    return os.path.join(work(), "toolchain", "%s-%s" % (pin["directory"], pin["sha256"][:12]))


def step_toolchain(args):
    pin = LOCK["swift"]
    dest = toolchain_dir()
    receipt = os.path.join(dest, ".lab-receipt.json")
    if os.path.exists(receipt):
        print(json.dumps({"toolchain": dest, "reused": True}))
        return
    cache = os.path.join(work(), "cache")
    os.makedirs(cache, exist_ok=True)
    archive = os.path.join(cache, pin["sha256"] + ".tar.gz")
    if not os.path.exists(archive):
        tmp = archive + ".partial-%d" % os.getpid()
        subprocess.run(["curl", "-fsSL", "--retry", "3", "-o", tmp, pin["url"]], check=True)
        if sha256_file(tmp) != pin["sha256"]:
            os.unlink(tmp)
            raise SystemExit("toolchain hash mismatch")
        os.rename(tmp, archive)
    if sha256_file(archive) != pin["sha256"]:
        raise SystemExit("cached toolchain hash mismatch")
    staging = dest + ".staging-%d" % os.getpid()
    os.makedirs(staging)
    subprocess.run(LIMIT + ["tar", "-xzf", archive, "-C", staging, "--no-same-owner"], check=True)
    os.rename(os.path.join(staging, pin["directory"]), dest)
    os.rmdir(staging)
    clang = os.path.join(dest, "usr", "bin", "clang")
    version = subprocess.run([clang, "--version"], stdout=subprocess.PIPE).stdout.decode().splitlines()[0]
    with open(receipt, "x") as f:
        json.dump({"url": pin["url"], "sha256": pin["sha256"], "clang": version, "extracted_utc": utc_now()}, f)
    print(json.dumps({"toolchain": dest, "clang": version}))


# ---- private host packages -------------------------------------------------------------
# A pinned package the archive has superseded is gone from apt's index; Launchpad keeps every published file under its
# exact name (the version without its epoch). MEASURED 12-12: all 21 deps pins there, none left in the ports pool.
LAUNCHPAD = "https://launchpad.net/ubuntu/+archive/primary/+files/"


def launchpad_fetch(pkg, deb):
    """Fetch one pinned .deb from Launchpad by its exact file name; refuse it unless its sha256 is the pin."""
    name = "%s_%s_arm64.deb" % (pkg["name"], pkg["version"].split(":", 1)[-1])
    if not re.fullmatch(r"[a-z0-9][a-z0-9.+~-]*_[A-Za-z0-9.+~-]+_arm64\.deb", name):
        raise SystemExit("refusing a package file name outside Debian's alphabet: %r" % name)
    tmp = deb + ".partial-%d" % os.getpid()
    try:
        try:
            with urllib.request.urlopen(LAUNCHPAD + name, timeout=120) as r, open(tmp, "wb") as f:
                shutil.copyfileobj(r, f)
        except (OSError, urllib.error.URLError) as e:
            raise SystemExit("package %s: apt does not serve it and Launchpad gave no file: %s" % (name, e))
        digest = sha256_file(tmp)
        if digest != pkg["sha256"]:
            raise SystemExit("package hash mismatch from Launchpad: %s %s (pin %s)" % (name, digest, pkg["sha256"]))
        os.rename(tmp, deb)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def deps_root():
    return os.path.join(work(), "deps", LOCK["deps"]["name"])


def step_deps(args):
    spec = LOCK["deps"]
    root = deps_root()
    receipt = os.path.join(root, ".lab-receipt.json")
    if os.path.exists(receipt):
        print(json.dumps({"deps": root, "reused": True}))
        return
    debdir = os.path.join(work(), "deps", "debs")
    os.makedirs(debdir, exist_ok=True)
    staging = root + ".staging-%d" % os.getpid()
    os.makedirs(staging)
    got = []
    for pkg in spec["packages"]:
        deb = os.path.join(debdir, "%s_%s_arm64.deb" % (pkg["name"], pkg["version"].replace(":", "%3a")))
        if not os.path.exists(deb):
            try:
                apt = subprocess.run(["apt-get", "download", "-q", "%s=%s" % (pkg["name"], pkg["version"])],
                                     cwd=debdir).returncode
            except FileNotFoundError:
                apt = "no apt-get"
            if apt:
                try:
                    launchpad_fetch(pkg, deb)
                except SystemExit:
                    shutil.rmtree(staging)
                    raise
        digest = sha256_file(deb)
        if digest != pkg["sha256"]:
            shutil.rmtree(staging)
            raise SystemExit("package hash mismatch: %s %s" % (pkg["name"], digest))
        subprocess.run(["dpkg-deb", "-x", deb, staging], check=True)
        got.append({"name": pkg["name"], "version": pkg["version"], "sha256": digest})
    os.rename(staging, root)
    with open(receipt, "x") as f:
        json.dump({"packages": got, "extracted_utc": utc_now(),
                   "note": "extracted privately with dpkg-deb -x; nothing installed on the host"}, f, indent=1)
    print(json.dumps({"deps": root, "packages": len(got)}))


# ---- configure / build -------------------------------------------------------------
def build_env():
    env = dict(os.environ)
    env["PATH"] = os.path.join(toolchain_dir(), "usr", "bin") + ":/usr/bin:/bin:/usr/sbin:/sbin"
    env.pop("CCACHE_DIR", None)
    return env


# the build's host tools outside the toolchain: CMake's generator and Darling's bootstrap_cmds (BISON_TARGET)
HOST_TOOLS = {"cmake": "cmake", "ninja": "ninja-build", "bison": "bison", "flex": "flex"}


def step_configure(args):
    src = os.path.join(work(), "src", "darling-" + (args.source_label or args.label))
    build = os.path.join(work(), "build", args.label)
    if os.path.exists(build):
        raise SystemExit("build tree exists: %s" % build)
    tc = os.path.join(toolchain_dir(), "usr", "bin")
    lacking = [t for t in HOST_TOOLS if not shutil.which(t, path=build_env()["PATH"])]
    if lacking:
        raise SystemExit("host tools missing: %s (Ubuntu: apt install %s)"
                         % (" ".join(lacking), " ".join(HOST_TOOLS[t] for t in lacking)))
    cmd = ["cmake", "-G", "Ninja", "-S", src, "-B", build,
           "-DCMAKE_C_COMPILER=" + os.path.join(tc, "clang"),
           "-DCMAKE_CXX_COMPILER=" + os.path.join(tc, "clang++")] + LOCK["cmake_profile"]
    if args.with_deps:
        root = deps_root()
        cmd += ["-DCMAKE_PREFIX_PATH=%s/usr" % root, "-DBoost_DIR=%s" % os.path.join(root, LOCK["deps"]["boost_dir"]),
                "-DBoost_NO_SYSTEM_PATHS=ON"]
    with fresh_log(args.label, "configure") as logf:
        os.makedirs(build)
        res = run_logged(cmd, logf, env=build_env())
    log = res["log"]
    out = record(args.label, "configure", {"source_tree": src, "build_tree": build, "with_deps": args.with_deps,
                                           "toolchain": toolchain_dir(), "result": res,
                                           "log_sha256": sha256_file(log), "log_tail": tail(log)})
    print(json.dumps({"configure_exit": res["exit"], "seconds": res["seconds"], "record": out}))
    return status(res["exit"])


def step_build(args):
    """One build invocation per label: every requested target appends to this invocation's log, and a
    second build of the label is refused (a retry uses a fresh label and build tree)."""
    build = os.path.join(work(), "build", args.label)
    if not os.path.isfile(os.path.join(build, "build.ninja")):
        raise SystemExit("no configured build tree: %s" % build)
    targets = args.target or LOCK["core_targets"]
    results = []
    with fresh_log(args.label, "build") as logf:
        for t in targets:
            res = run_logged(["ninja", "-C", build, "-j%d" % JOBS] + (["-k", "0"] if args.ninja_keep_going else [])
                             + [t], logf, env=build_env())
            res["target"] = t
            results.append(res)
            if res["exit"] and not args.keep_going:
                break
    log = logf.name
    first_error = first_errors(log)
    out = record(args.label, "build", {
        "build_tree": build, "targets": results, "log_sha256": sha256_file(log),
        "first_errors": first_error, "log_tail": tail(log)})
    print(json.dumps({"targets": [(r["target"], r["exit"], r["seconds"]) for r in results], "record": out}))
    return status(*[r["exit"] for r in results]) if results else 1


def status(*codes):
    """CLI status for raw command statuses: 0 only when every one is 0. A signal shows up as a negative
    returncode, so folding with max() would turn [0, -9] into success; the raw values stay in the record."""
    return 0 if all(c == 0 for c in codes) else 1


def tail(path, n=40):
    with open(path, "rb") as f:
        f.seek(0, 2)
        f.seek(max(0, f.tell() - 16384))
        return f.read().decode("utf-8", "replace").splitlines()[-n:]


def first_errors(path, n=40):
    out = []
    with open(path, "rb") as f:
        for line in f:
            s = line.decode("utf-8", "replace").rstrip()
            if " error:" in s or s.startswith("FAILED:") or "fatal error" in s or "undefined reference" in s or \
                    "ld: " in s and ("error" in s or "undefined" in s):
                out.append(s[:400])
                if len(out) >= n:
                    break
    return out


# ---- inspect -------------------------------------------------------------------------
def describe_elf(path):
    rd = subprocess.run(["readelf", "-h", "-l", "-d", "-W", path], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    text = rd.stdout.decode("utf-8", "replace")
    info = {"format": "elf"}
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("Machine:"):
            info["machine"] = s.split(":", 1)[1].strip()
        elif s.startswith("Type:"):
            info["elf_type"] = s.split(":", 1)[1].strip()
        elif "Requesting program interpreter" in s:
            info["interpreter"] = s.split(":", 1)[1].strip(" ]")
        elif "(NEEDED)" in s:
            info.setdefault("needed", []).append(s.split("[", 1)[1].rstrip("]"))
        elif "(RUNPATH)" in s or "(RPATH)" in s:
            info.setdefault("runpath", []).append(s.split("[", 1)[1].rstrip("]"))
    return info


def describe_macho(path):
    data = open(path, "rb").read()
    img, sl = macho.arm64_image(data)
    info = {"format": "mach-o", "slices": sl}
    if img is None:
        info["error"] = "no arm64 slice"
        return info
    info.update(img.summary())
    exports = img.exports()
    imports = img.imports()
    names = ["<self>"] + [d["path"] for d in img.dylibs]
    by_lib = {}
    for imp in imports:
        o = imp["ordinal"]
        lib = names[o] if 0 <= o < len(names) else {-1: "<main>", -2: "<flat>", -3: "<weak>"}.get(o, "ordinal %d" % o)
        by_lib[lib] = by_lib.get(lib, 0) + 1
    info["exports"] = len(exports)
    info["reexported_symbols"] = sum(1 for e in exports.values() if e["reexport"])
    info["imports_by_library"] = by_lib
    info["flat_or_dynamic_lookup_imports"] = by_lib.get("<flat>", 0)
    return info


def describe(path):
    with open(path, "rb") as f:
        head = f.read(4)
    if head == b"\x7fELF":
        info = describe_elf(path)
    elif head in (b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe"):
        info = describe_macho(path)
    else:
        info = {"format": "unknown", "magic": head.hex()}
    info.update({"path": path, "bytes": os.path.getsize(path), "sha256": sha256_file(path)})
    return info


def step_inspect(args):
    build = os.path.join(work(), "build", args.label)
    found, missing = [], []
    for rel in LOCK["core_artifacts"]:
        p = os.path.join(build, rel)
        if os.path.exists(p):
            found.append(describe(p))
        else:
            missing.append(rel)
    out = record(args.label, "inspect-%s" % utc_now().replace(":", ""),
                 {"build_tree": build, "artifacts": found, "missing": missing,
                  "scope": "compile/link identity only; nothing was executed"})
    print(json.dumps({"found": [(os.path.relpath(a["path"], build), a.get("machine") or a.get("cputype"),
                                 a.get("filetype") or a.get("elf_type")) for a in found],
                      "missing": missing, "record": out}))
    return 1 if missing else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("source")
    s.add_argument("--label", required=True)
    s.add_argument("--patched", action="store_true", help="apply the patch set from inputs.lock.json")
    s.add_argument("--fork", help="the clone of the fork at its pin (default: the work folder's fork/)")
    sub.add_parser("nested")
    sub.add_parser("toolchain")
    sub.add_parser("deps")
    c = sub.add_parser("configure")
    c.add_argument("--label", required=True)
    c.add_argument("--source-label")
    c.add_argument("--with-deps", action="store_true")
    b = sub.add_parser("build")
    b.add_argument("--label", required=True)
    b.add_argument("--target", action="append")
    b.add_argument("--keep-going", action="store_true", help="continue with the next target after a failure")
    b.add_argument("--ninja-keep-going", action="store_true", help="ninja -k 0: report every failing edge")
    i = sub.add_parser("inspect")
    i.add_argument("--label", required=True)
    args = ap.parse_args()
    return {"source": step_source, "nested": step_nested, "toolchain": step_toolchain, "deps": step_deps, "configure": step_configure,
            "build": step_build, "inspect": step_inspect}[args.cmd](args) or 0


if __name__ == "__main__":
    sys.exit(main())
