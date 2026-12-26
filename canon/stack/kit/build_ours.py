#!/usr/bin/env python3
"""Build Frostline's own dylibs of the kit from this tree, every input pinned by content (the derive spec pins each by sha256).

  build_ours.py toolchain --work DIR [--jobs N]
  build_ours.py fetch     --work DIR
  build_ours.py build     --work DIR --sdk .../iPhoneSimulator.sdk
  build_ours.py lavapipe  --work DIR

DIR is a work folder outside the repository; FROSTLINE_OURS_WORK names it when --work is not given. There is no default.

toolchain  Swift 6.3.3 for Linux (a download, sha256 and size checked) and cctools-port's ld64, built here from libtapi and
           cctools-port (git, commit AND tree checked) and Ubuntu's uuid-dev (sha256): DIR/toolchain, with toolchain.json
           (the sha256 of every file of it, checked again by `build`).
fetch      darlinghq/indium at the pinned commit (its tree checked), with runtime/indium-metal/indium-patches applied in name
           order (a patch that does not apply is refused, naming it); the Vulkan and LLVM 19 headers from two pinned Ubuntu
           packages; Darling's elfcalls.h as the in-tree series leaves it (its git blob id pinned): DIR/inputs, inputs.json.
           Also every lavapipe input (Mesa's sources, the sysroot and tool packages, the wheels) into DIR/downloads.
build      your iPhoneSimulator SDK (Apple's: your own, given by path; never fetched, copied or recorded beyond its version and
           the sha256 of its SDKSettings.json) of the version the runtime descriptor names, then the five dylibs and the
           lavapipe Vulkan driver into DIR/out, with DIR/out/build-ours.json: every input with its sha256 and each output's
           sha256 next to the derive spec's pin.
lavapipe   the lavapipe Vulkan driver alone (no SDK) into DIR/lavapipe-out, with its record: Mesa from Ubuntu 24.04's
           source package and its series, runtime/lavapipe/patches, compiled by the toolchain's clang and lld against a
           sysroot of pinned Ubuntu 24.04 packages (LLVM 19 shared: the host's libLLVM.so.19.1), with pinned build tools and
           Python wheels. Needs CPython 3.12, ninja, pkgconf and git on the host (their versions are recorded), and libllvm19
           and libdrm2 to run what it built: the driver draws runtime/lavapipe/tests, and one that dies or draws it wrong is
           refused.

What is built is what was hashed. Every file is read once (regular files only: a symlink, FIFO or device is refused), hashed,
and the build reads a fresh copy written from those bytes (DIR/build, made new by each build). git runs only in repositories
this script made, with no system or user config, no hooks, no replace objects; a git file's bytes are checked against its
blob id here. The tree's own sources (runtime/indium-metal, runtime/ui-runtime-inputs/guards) are read the same way and
their sha256 recorded; this script never asks git about the checkout.

The derive step takes the result with `derive_inputs.py derive --ours DIR/out` (see there): by default only when every built
dylib equals its pin, so the kit has the release's bytes.
"""

from __future__ import annotations

import argparse
import ctypes
import fcntl
import hashlib
import io
import json
import os
import re
import shlex
import shutil
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path
from types import ModuleType

HERE = Path(__file__).resolve().parent
STACK = HERE.parent
REPO = STACK.parent.parent
LOCK = HERE / "ours.lock.json"
LAVAPIPE_LOCK = (
    HERE / "lavapipe.lock.json"
)  # apart: a lavapipe pin never moves the dylibs' source record
SPEC = STACK / "derive-spec/spec.json"
INDIUM_SRC = REPO / "runtime/indium-metal"
GUARDS_SRC = REPO / "runtime/ui-runtime-inputs/guards"
FORMAT = "frostline-ours-build-1"
WORK_MARK = ".frostline-ours-work"  # a work folder this script made: the only kind it deletes inside
LOCK_LABEL = "canon/stack/kit/ours.lock.json"  # how build.sh's layer stamp lists the lock (labctl's layerDigest the same)
CLANG_REL = "usr/bin/clang"
LD_REL = "cctools/bin/arm64-apple-darwin-ld"
# The layer's sources build.sh compiles (labctl's isLayerSource): the tree files the Indium build reads.
INDIUM_TREE = ("FLIndiumMetal.mm", "fl_elfcalls.c", "build.sh", "third_party")


class Refused(Exception):
    """A refusal: the message says what was wanted and what was found."""


def say(**kw: object) -> None:
    print(json.dumps(kw), flush=True)


def sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def blob_id(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()  # noqa: S324 (git's object id, compared, not trusted)


def read_regular(path: Path) -> bytes:
    """A regular file's bytes, read once through one descriptor; anything else (a symlink included) is refused."""
    try:
        fd = os.open(
            path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        )  # NONBLOCK: a FIFO is refused, not waited on
    except OSError as e:
        raise Refused(
            f"{path}: cannot be read as a regular file ({e.strerror})"
        ) from None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise Refused(f"{path} is not a regular file")
        with os.fdopen(fd, "rb", closefd=False) as f:
            return f.read()
    finally:
        os.close(fd)


def read_tree(root: Path, names: list[str] | None = None) -> dict[str, bytes]:
    """Every file under ROOT (or under each of NAMES in it), by relative path; only folders and regular files."""
    out: dict[str, bytes] = {}

    def walk(p: Path, rel: str) -> None:
        st = os.lstat(p)
        if stat.S_ISDIR(st.st_mode):
            for c in sorted(os.listdir(p)):
                walk(p / c, f"{rel}/{c}" if rel else c)
        elif stat.S_ISREG(st.st_mode):
            out[rel] = read_regular(p)
        else:
            raise Refused(f"{p} is neither a folder nor a regular file")

    for n in names if names is not None else [""]:
        walk(root / n if n else root, n)
    return out


def listing(files: dict[str, bytes]) -> dict[str, str]:
    return {k: sha_bytes(v) for k, v in sorted(files.items())}


def digest(files: dict[str, str]) -> str:
    """One sha256 for a set of files: of their `sha256  name` lines in name order."""
    return sha_bytes("".join(f"{h}  {n}\n" for n, h in sorted(files.items())).encode())


def safe_rel(rel: str) -> str:
    """REL as a path inside a folder: relative, no empty, `.`, `..` or `.git` part; refused otherwise."""
    parts = rel.split("/")
    if rel.startswith("/") or any(x in ("", ".", "..", ".git") for x in parts):
        raise Refused(f"{rel!r}: not a plain path inside its folder; refused")
    return rel


def write_tree(
    root: Path, files: dict[str, bytes], modes: dict[str, int] | None = None
) -> None:
    for rel, data in files.items():
        p = root / safe_rel(rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        os.chmod(p, (modes or {}).get(rel, 0o644))


def lock() -> dict:
    return json.loads(read_regular(LOCK))


def work_dir(arg: str | None) -> Path:
    w = arg or os.environ.get("FROSTLINE_OURS_WORK")
    if not w:
        raise Refused(
            "name the work folder: --work DIR or FROSTLINE_OURS_WORK (there is no default)"
        )
    p = Path(w).resolve()
    if p == REPO or REPO in p.parents:
        raise Refused(
            f"the work folder {p} is inside the repository; use a folder outside it"
        )
    if p in REPO.parents or p == Path.home().resolve() or p == Path(p.anchor):
        raise Refused(
            f"the work folder {p} holds the repository or is your home or the root: use a folder of its own"
        )
    if p.exists() and not (p / WORK_MARK).is_file():
        if not p.is_dir() or any(p.iterdir()):
            raise Refused(
                f"the work folder {p} is not empty and has no {WORK_MARK}: build_ours.py deletes inside its work folder, "
                "so it takes only an empty folder or one it made"
            )
    p.mkdir(parents=True, exist_ok=True)
    (p / WORK_MARK).touch()
    return p


def hold_work(work: Path) -> int:
    """One build_ours.py at a time per work folder (the lock goes with the process)."""
    fd = os.open(work / ".lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        raise Refused(
            f"another build_ours.py is using {work}; wait for it or use another folder"
        ) from None
    return fd


def fresh(p: Path) -> Path:
    """P made empty. Only folders this script names inside the work folder are passed here."""
    if not any((q / WORK_MARK).is_file() for q in p.parents):
        raise Refused(f"{p} is not inside a build_ours.py work folder; nothing deleted")
    if p.is_symlink() or p.is_file():
        p.unlink()
    elif p.exists():
        shutil.rmtree(p)
    p.mkdir(parents=True)
    return p


# ---------------------------------------------------------------------------------------------------- downloads


def download(pin: dict, work: Path) -> Path:
    """The pinned file in WORK/downloads, downloaded unless a good copy is there (sha256 and size checked either way)."""
    name = pin["url"].rsplit("/", 1)[1]
    p = work / "downloads" / name
    p.parent.mkdir(parents=True, exist_ok=True)
    if (
        p.exists()
        and not p.is_symlink()
        and p.is_file()
        and p.stat().st_size == pin["bytes"]
    ):
        return p  # its bytes are checked by whoever reads it (read_pinned or the hashing tar reader)
    tmp = p.with_name(p.name + ".part")
    h = hashlib.sha256()
    with urllib.request.urlopen(pin["url"], timeout=300) as r, open(tmp, "wb") as o:  # noqa: S310 (a pinned https URL)
        for block in iter(lambda: r.read(1 << 22), b""):
            h.update(block)
            o.write(block)
    if tmp.stat().st_size != pin["bytes"] or h.hexdigest() != pin["sha256"]:
        tmp.unlink()
        raise Refused(
            f"{pin['url']} did not give the pinned file (sha256 {pin['sha256'][:12]}, {pin['bytes']} bytes)"
        )
    os.replace(tmp, p)
    say(stage="download", file=name)
    return p


def read_pinned(pin: dict, work: Path) -> bytes:
    data = read_regular(download(pin, work))
    if len(data) != pin["bytes"] or sha_bytes(data) != pin["sha256"]:
        raise Refused(
            f"{pin['url'].rsplit('/', 1)[1]} in the downloads folder is not the pinned file; delete it and run again"
        )
    return data


def deb_data(data: bytes) -> tarfile.TarFile:
    """The data.tar of a Debian package's bytes, opened (zstd through the zstd tool, xz and gzip in Python)."""
    ar = load_derive_inputs().ar_members(data)
    name = next((n for n in ar if n.startswith("data.tar")), None)
    if name is None:
        raise Refused("the package has no data.tar member")
    raw = ar[name]
    if name.endswith(".zst"):
        if shutil.which("zstd") is None:
            raise Refused(
                "reading the pinned Ubuntu packages needs the zstd tool (apt install zstd)"
            )
        raw = subprocess.run(
            ["zstd", "-dc"], input=raw, capture_output=True, check=True
        ).stdout
    return tarfile.open(fileobj=io.BytesIO(raw))


def deb_tree(data: bytes, members: dict[str, str] | list[str]) -> dict[str, bytes]:
    """Files under each member prefix of a pinned Debian package's data (folder prefixes end in /). A symlink or any other
    non-regular entry under a prefix is refused."""
    want = members if isinstance(members, dict) else {m: m for m in members}
    out: dict[str, bytes] = {}
    with deb_data(data) as t:
        for info in t.getmembers():
            name = info.name.removeprefix("./")
            for src, dst in want.items():
                if not (name.startswith(src) if src.endswith("/") else name == src):
                    continue
                if info.isdir():
                    break
                if not info.isreg():
                    raise Refused(f"the package entry {name} is not a regular file")
                f = t.extractfile(info)
                assert f is not None
                out[dst + name[len(src) :] if src.endswith("/") else dst] = f.read()
                break
    for src in want:
        if not any(k.startswith(want[src]) for k in out):
            raise Refused(f"the package has nothing under {src}")
    return out


def load_derive_inputs() -> ModuleType:
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "derive_inputs_bo", HERE / "derive_inputs.py"
    )
    assert spec is not None and spec.loader is not None
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class HashingReader(io.RawIOBase):
    """A file read once, its sha256 taken as it is read (the tar reader extracts the bytes it hashes)."""

    def __init__(self, f: io.BufferedReader) -> None:
        self.f, self.h, self.n = f, hashlib.sha256(), 0

    def readable(self) -> bool:
        return True

    def readinto(self, b: bytearray) -> int:  # type: ignore[override]
        data = self.f.read(len(b))
        self.h.update(data)
        self.n += len(data)
        b[: len(data)] = data
        return len(data)


def unpack_pinned_tar(pin: dict, work: Path, dest: Path) -> None:
    """Extract the pinned tar into DEST from one read of it; on a sha256 or size mismatch nothing is left."""
    p = download(pin, work)
    fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW)
    tmp = Path(tempfile.mkdtemp(dir=dest.parent, prefix=".unpack-"))
    try:
        with os.fdopen(fd, "rb") as f:
            r = HashingReader(f)  # type: ignore[arg-type]
            with tarfile.open(fileobj=io.BufferedReader(r), mode="r|gz") as t:
                t.extractall(tmp, filter="data")
            while r.read(1 << 20):
                pass
        if r.n != pin["bytes"] or r.h.hexdigest() != pin["sha256"]:
            raise Refused(
                f"{p.name} is not the pinned file (sha256 {pin['sha256'][:12]}); delete it and run again"
            )
        if dest.exists():
            shutil.rmtree(dest)
        os.replace(tmp, dest)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------------------------------- git, isolated


def git_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_NO_REPLACE_OBJECTS="1",
        GIT_TERMINAL_PROMPT="0",
    )
    return env


def git(
    repo: Path, *args: str, data: bytes | None = None, env: dict[str, str] | None = None
) -> bytes:
    cmd = [
        "git",
        "-c",
        "core.hooksPath=" + os.devnull,
        "-c",
        "core.fsmonitor=false",
        "-C",
        str(repo),
        *args,
    ]
    r = subprocess.run(cmd, input=data, capture_output=True, env=env or git_env())
    if r.returncode != 0:
        raise Refused(
            f"git {' '.join(args[:2])} failed: {r.stderr.decode(errors='replace').strip()[-400:]}"
        )
    return r.stdout


def git_fetch(pin: dict, repo: Path) -> None:
    """A repository of our own (fresh) holding PIN's commit, whose id and tree are checked."""
    fresh(repo)
    git(repo, "init", "-q")
    git(repo, "fetch", "-q", "--depth", "1", pin["git"], pin["commit"])
    got = git(repo, "rev-parse", "--verify", "FETCH_HEAD^{commit}").decode().strip()
    tree = git(repo, "rev-parse", "--verify", "FETCH_HEAD^{tree}").decode().strip()
    if got != pin["commit"] or tree != pin["tree"]:
        raise Refused(
            f"{pin['git']}: wanted commit {pin['commit']} tree {pin['tree']}, got commit {got} tree {tree}"
        )


def git_tree_files(
    repo: Path, tree: str, links: bool = False
) -> tuple[dict[str, bytes], dict[str, int], dict[str, str]]:
    """TREE's files read from the object store (no checkout, so no attributes or filters), each checked by its blob id.
    Returns (files, modes, symlinks). A symlink is refused unless LINKS, and then only one that stays inside the tree;
    a submodule is refused."""
    files: dict[str, bytes] = {}
    modes: dict[str, int] = {}
    symlinks: dict[str, str] = {}
    rows = [
        r
        for r in git(repo, "ls-tree", "-r", "-z", "--full-tree", tree).split(b"\0")
        if r
    ]
    want = []
    for r in rows:
        meta, path = r.split(b"\t", 1)
        mode, kind, oid = meta.decode().split()
        want.append((mode, kind, oid, path.decode()))
    batch = git(
        repo,
        "cat-file",
        "--batch",
        data="".join(oid + "\n" for _, _, oid, _ in want).encode(),
    )
    i = 0
    for mode, kind, oid, path in want:
        head_end = batch.index(b"\n", i)
        _, _, size = batch[i:head_end].decode().split()
        body = batch[head_end + 1 : head_end + 1 + int(size)]
        i = head_end + 2 + int(size)
        if kind != "blob" or blob_id(body) != oid:
            raise Refused(f"{path}: object {oid} is not the blob its tree names")
        if mode == "120000":
            target = body.decode()
            inside = os.path.normpath(os.path.join(os.path.dirname(path), target))
            if (
                not links
                or target.startswith("/")
                or inside == ".."
                or inside.startswith("../")
            ):
                raise Refused(f"{path} is a symlink ({target}); refused")
            safe_rel(path)
            symlinks[path] = target
        elif mode in ("100644", "100755"):
            files[path] = body
            modes[path] = 0o755 if mode == "100755" else 0o644
        else:
            raise Refused(
                f"{path}: mode {mode} (a submodule or other entry) is refused"
            )
    for path in symlinks:
        if resolve_inside(path, symlinks) is None:
            raise Refused(
                f"{path} -> {symlinks[path]} leaves the tree through its link chain; refused"
            )
    return files, modes, symlinks


def resolve_inside(path: str, symlinks: dict[str, str]) -> str | None:
    """PATH resolved inside a tree whose links are SYMLINKS, every link in the chain followed; None when it leaves the
    tree, is absolute or loops."""
    todo, cur, hops = path.split("/"), [], 0
    while todo:
        c = todo.pop(0)
        if c in ("", "."):
            continue
        if c == "..":
            if not cur:
                return None
            cur.pop()
            continue
        cur.append(c)
        target = symlinks.get("/".join(cur))
        if target is not None:
            hops += 1
            if hops > 40 or target.startswith("/"):
                return None
            cur.pop()
            todo = target.split("/") + todo
    return "/".join(cur)


def materialize(
    repo: Path, tree: str, dest: Path, links: bool = False
) -> dict[str, str]:
    files, modes, symlinks = git_tree_files(repo, tree, links)
    fresh(dest)
    write_tree(dest, files, modes)
    for path, target in symlinks.items():
        (dest / path).parent.mkdir(parents=True, exist_ok=True)
        os.symlink(target, dest / path)
    return listing(files)


# ---------------------------------------------------------------------------------------------------- toolchain


def toolchain(work: Path, jobs: int) -> dict:
    tc = lock()["toolchain"]
    root = work / "toolchain"
    root.mkdir(exist_ok=True)
    (root / "toolchain.json").unlink(missing_ok=True)
    swift = root / tc["swift"]["directory"]
    unpack_pinned_tar(tc["swift"], work, root / ".swift")
    if swift.exists():
        shutil.rmtree(swift)
    inner = root / ".swift" / tc["swift"]["directory"]
    if not inner.is_dir():
        raise Refused(f"the Swift archive has no {tc['swift']['directory']}/")
    os.replace(inner, swift)
    shutil.rmtree(root / ".swift")
    say(stage="toolchain", swift=str(swift))
    src = work / "toolchain-src"
    src.mkdir(exist_ok=True)
    srcs = {}
    for name in ("libtapi", "cctools"):
        git_fetch(tc[name], src / f"{name}.git")
        materialize(src / f"{name}.git", tc[name]["tree"], src / name, links=True)
        srcs[name] = src / name
    deps = fresh(src / "deps")
    write_tree(
        deps, deb_tree(read_pinned(tc["uuid_dev"], work), tc["uuid_dev"]["members"])
    )
    prefix = fresh(root / "cctools")
    block = fresh(src / "include/block")
    shutil.copyfile(swift / "usr/lib/swift/Block/Block.h", block / "Block.h")
    env = dict(
        os.environ,
        PATH=f"{swift / 'usr/bin'}{os.pathsep}{os.environ.get('PATH', '')}",
        CC="clang",
        CXX="clang++",
        JOBS=str(jobs),
        NINJA="1",
        INSTALLPREFIX=str(prefix),
        SOURCE_DATE_EPOCH="0",
    )

    def run(step: str, argv: list[str], cwd: Path) -> None:
        log = work / "logs" / f"{step}.log"
        log.parent.mkdir(exist_ok=True)
        with open(log, "w") as o:
            r = subprocess.run(
                argv, cwd=cwd, env=env, stdout=o, stderr=subprocess.STDOUT
            )
        if r.returncode != 0:
            raise Refused(f"toolchain step {step} failed ({r.returncode}); see {log}")
        say(stage="toolchain", step=step)

    run("libtapi-build", ["./build.sh"], srcs["libtapi"])
    run("libtapi-install", ["./install.sh"], srcs["libtapi"])
    build = fresh(src / "build-cctools")
    flags = f"-O2 -I{swift}/usr/lib/swift -I{src / 'include'} -I{deps}/usr/include"
    ldflags = (
        f"-L{swift}/usr/lib/swift/linux -L{deps}/usr/lib/aarch64-linux-gnu "
        f"-Wl,-rpath,{swift}/usr/lib/swift/linux -Wl,-rpath,{prefix}/lib"
    )
    run(
        "cctools-configure",
        [
            str(srcs["cctools"] / "cctools/configure"),
            f"--prefix={prefix}",
            "--target=arm64-apple-darwin",
            "--disable-lto-support",
            f"--with-libtapi={prefix}",
            "CC=clang",
            "CXX=clang++",
            f"CFLAGS={flags}",
            f"CXXFLAGS={flags}",
            f"LDFLAGS={ldflags}",
        ],
        build,
    )
    run("cctools-build", ["make", f"-j{jobs}"], build)
    run("cctools-install", ["make", "install"], build)
    files = toolchain_files(root)
    rec = {
        "format": "frostline-ours-toolchain-1",
        "lock_sha256": sha_bytes(read_regular(LOCK)),
        "pins": tc,
        "host_tools": host_tools(),
        "files": len(files),
        "digest": digest(files),
        "ld_sha256": files[LD_REL],
        "ld_version": subprocess.run(
            [str(root / LD_REL), "-v"], capture_output=True, text=True
        ).stderr.splitlines()[:1],
    }
    (root / "toolchain.json").write_text(
        json.dumps(rec, indent=1, sort_keys=True) + "\n"
    )
    say(stage="toolchain", done=str(root), files=len(files), digest=rec["digest"])
    return rec


def toolchain_files(root: Path) -> dict[str, str]:
    """sha256 of every regular file of the toolchain (symlinks by their target text), toolchain.json left out."""
    out: dict[str, str] = {}
    for d, subdirs, names in os.walk(root):
        subdirs.sort()
        for n in sorted(names) + [
            s for s in subdirs if os.path.islink(os.path.join(d, s))
        ]:
            p = Path(d) / n
            rel = p.relative_to(root).as_posix()
            if rel == "toolchain.json":
                continue
            st = os.lstat(p)
            if stat.S_ISLNK(st.st_mode):
                out[rel] = "link:" + os.readlink(p)
            elif stat.S_ISREG(st.st_mode):
                h = hashlib.sha256()
                with open(p, "rb") as f:
                    for block in iter(lambda: f.read(1 << 22), b""):
                        h.update(block)
                out[rel] = h.hexdigest()
            else:
                raise Refused(f"{p} in the toolchain is neither a file nor a link")
    return out


def host_tools() -> dict[str, str]:
    out = {}
    for t in ("cmake", "ninja", "make", "python3", "git"):
        exe = shutil.which(t)
        if exe:
            r = subprocess.run([exe, "--version"], capture_output=True, text=True)
            out[t] = (
                (r.stdout or r.stderr).splitlines()[0]
                if (r.stdout or r.stderr)
                else "?"
            )
    return out


def checked_toolchain(work: Path) -> tuple[Path, Path, dict]:
    root = work / "toolchain"
    try:
        rec = json.loads(read_regular(root / "toolchain.json"))
    except Refused:
        raise Refused(
            f"no toolchain in {root}: run build_ours.py toolchain --work {work}"
        ) from None
    if rec.get("pins") != lock()["toolchain"]:
        raise Refused(
            "the toolchain was built from other pins than ours.lock.json's: run build_ours.py toolchain again"
        )
    files = toolchain_files(root)
    if digest(files) != rec["digest"]:
        raise Refused(
            f"the toolchain in {root} changed since it was built: run build_ours.py toolchain again"
        )
    swift = root / lock()["toolchain"]["swift"]["directory"]
    return (
        swift / CLANG_REL,
        root / LD_REL,
        {
            "digest": rec["digest"],
            "files": rec["files"],
            "ld_sha256": rec["ld_sha256"],
            "ld_version": rec["ld_version"],
            "host_tools": rec["host_tools"],
        },
    )


# ---------------------------------------------------------------------------------------------------- fetch


def series_patches(folder: Path) -> list[tuple[str, bytes]]:
    """The *.patch files of FOLDER in name order, each read once; any other entry but README.md is refused."""
    out = []
    for n in sorted(os.listdir(folder)):
        if n == "README.md":
            continue
        if not n.endswith(".patch"):
            raise Refused(f"{folder / n}: not a patch")
        out.append((n, read_regular(folder / n)))
    if not out:
        raise Refused(f"{folder} has no patches")
    return out


def fetch(work: Path) -> dict:
    lk = lock()
    inputs = work / "inputs"
    inputs.mkdir(exist_ok=True)
    (inputs / "inputs.json").unlink(missing_ok=True)
    ind = lk["indium"]
    repo = work / "inputs-src/indium.git"
    git_fetch(ind, repo)
    patches = series_patches(REPO / ind["patches"])
    patched = apply_patches(repo, ind["tree"], patches, ind["patches"])
    src = materialize(repo, patched, work / "inputs/indium")
    say(stage="fetch", indium=ind["commit"], patches=len(patches), patched_tree=patched)
    heads = {}
    for name in ("vulkan", "llvm"):
        pin = lk["headers"][name]
        files = deb_tree(read_pinned(pin, work), pin["members"])
        write_tree(fresh(inputs / name), files)
        heads[name] = {
            "sha256": pin["sha256"],
            "files": len(files),
            "digest": digest(listing(files)),
        }
        say(stage="fetch", headers=name, files=len(files))
    elf = elfcalls(lk["headers"]["elfcalls"])
    write_tree(fresh(inputs / "elfcalls"), {"elfcalls.h": elf["bytes"]})
    lvp = {}
    for p in lavapipe_pins(lavapipe_lock()):
        read_pinned(
            p, work
        )  # downloaded and checked now, read again (and checked again) by the build
        lvp[p["url"].rsplit("/", 1)[1]] = p["sha256"]
    say(stage="fetch", lavapipe_inputs=len(lvp))
    rec = {
        "format": "frostline-ours-inputs-1",
        "lock_sha256": sha_bytes(read_regular(LOCK)),
        "indium": {
            "git": ind["git"],
            "commit": ind["commit"],
            "tree": ind["tree"],
            "patched_tree": patched,
            "patches": {n: sha_bytes(d) for n, d in patches},
            "files": len(src),
            "digest": digest(src),
        },
        "headers": dict(
            heads,
            elfcalls={
                "blob": elf["blob"],
                "sha256": sha_bytes(elf["bytes"]),
                "patches": elf["patches"],
            },
        ),
        "lavapipe": lvp,
        "files": {
            "indium": src,
            **{
                n: listing(read_tree(inputs / n))
                for n in ("vulkan", "llvm", "elfcalls")
            },
        },
    }
    (inputs / "inputs.json").write_text(
        json.dumps(rec, indent=1, sort_keys=True) + "\n"
    )
    say(stage="fetch", done=str(inputs))
    return rec


def apply_patches(
    repo: Path, tree: str, patches: list[tuple[str, bytes]], where: str
) -> str:
    """TREE with PATCHES applied in order, in an index of our own (no checkout); the patched tree's id. The bytes applied are
    the bytes read (and hashed by the caller)."""
    index = repo / ".git/fl-index"
    env = dict(git_env(), GIT_INDEX_FILE=str(index))
    index.unlink(missing_ok=True)
    git(repo, "read-tree", tree, env=env)
    for name, data in patches:
        try:
            git(repo, "apply", "--cached", "-", data=data, env=env)
        except Refused as e:
            raise Refused(
                f"{where}/{name} does not apply to {tree[:12]} plus the patches before it: {e}"
            ) from None
    return git(repo, "write-tree", env=env).decode().strip()


def elfcalls(pin: dict) -> dict:
    """Darling's elfcalls.h from the in-tree series: the series patches that touch it, in name order, applied to nothing."""
    marker = f"diff --git a/{pin['path']} b/{pin['path']}".encode()
    used = [(n, d) for n, d in series_patches(REPO / pin["series"]) if marker in d]
    with tempfile.TemporaryDirectory() as t:
        repo = Path(t)
        git(repo, "init", "-q")
        for n, d in used:
            try:
                git(repo, "apply", "--cached", f"--include={pin['path']}", "-", data=d)
            except Refused as e:
                raise Refused(
                    f"{pin['series']}/{n} does not apply to {pin['path']}: {e}"
                ) from None
        oid = git(repo, "rev-parse", f":{pin['path']}").decode().strip()
        data = git(repo, "cat-file", "blob", oid)
    if blob_id(data) != pin["blob"]:
        raise Refused(
            f"the series gives {pin['path']} as blob {blob_id(data)}, ours.lock.json pins {pin['blob']}: "
            "a series change moved the header; re-pin it (and check Indium still matches the struct)"
        )
    return {
        "bytes": data,
        "blob": pin["blob"],
        "patches": {n: sha_bytes(d) for n, d in used},
    }


def checked_inputs(work: Path) -> tuple[dict, dict[str, dict[str, bytes]]]:
    """The fetched inputs, each folder read once and checked against inputs.json and the lock."""
    inputs = work / "inputs"
    try:
        rec = json.loads(read_regular(inputs / "inputs.json"))
    except Refused:
        raise Refused(
            f"no fetched inputs in {inputs}: run build_ours.py fetch --work {work}"
        ) from None
    lk = lock()
    ind = rec["indium"]
    if (ind["commit"], ind["tree"]) != (lk["indium"]["commit"], lk["indium"]["tree"]):
        raise Refused(
            "the fetched Indium is not ours.lock.json's commit: run build_ours.py fetch again"
        )
    have = {n: p for n, p in series_patches(REPO / lk["indium"]["patches"])}
    if ind["patches"] != {n: sha_bytes(d) for n, d in have.items()}:
        raise Refused(
            "indium-patches changed since the fetch: run build_ours.py fetch again"
        )
    if rec["headers"]["elfcalls"]["blob"] != lk["headers"]["elfcalls"]["blob"] or any(
        rec["headers"][n]["sha256"] != lk["headers"][n]["sha256"]
        for n in ("vulkan", "llvm")
    ):
        raise Refused(
            "the fetched headers are not ours.lock.json's: run build_ours.py fetch again"
        )
    if rec.get("lavapipe") != {
        p["url"].rsplit("/", 1)[1]: p["sha256"] for p in lavapipe_pins(lavapipe_lock())
    }:
        raise Refused(
            "the fetched lavapipe inputs are not lavapipe.lock.json's: run build_ours.py fetch again"
        )
    # the patch bytes checked against the fetch: build() stages them with the layer's sources
    trees = {"indium-patches": dict(have)}
    for n in ("indium", "vulkan", "llvm", "elfcalls"):
        files = read_tree(inputs / n)
        if listing(files) != rec["files"][n]:
            raise Refused(
                f"{inputs / n} changed since the fetch: run build_ours.py fetch again"
            )
        trees[n] = files
    return rec, trees


# ---------------------------------------------------------------------------------------------------- lavapipe


def lavapipe_lock() -> dict:
    return json.loads(read_regular(LAVAPIPE_LOCK))


def lavapipe_pins(lv: dict) -> list[dict]:
    """Every download of the lavapipe build (LV: lavapipe.lock.json): Mesa's two source files, the sysroot and tool packages,
    the wheels."""
    return [
        lv["mesa"]["orig"],
        lv["mesa"]["debian"],
        *lv["sysroot"],
        *lv["tools"],
        *lv["wheels"],
    ]


def rooted(member: tarfile.TarInfo, dest: str) -> tarfile.TarInfo | None:
    """tarfile's data filter, after an absolute symlink target is made relative to the tree it is unpacked into (a sysroot
    is a root of its own: /usr/lib/x means DEST/usr/lib/x)."""
    if member.issym() and member.linkname.startswith("/"):
        here = os.path.dirname(member.name.removeprefix("./")) or "."
        member = member.replace(
            linkname=os.path.relpath(member.linkname.lstrip("/") or ".", here),
            deep=False,
        )
    return tarfile.data_filter(member, dest)


def unpack_debs(pins_: list[dict], work: Path, dest: Path) -> None:
    """The pinned packages unpacked into DEST, each from one checked read of its bytes."""
    fresh(dest)
    for pin in pins_:
        with deb_data(read_pinned(pin, work)) as t:
            try:
                t.extractall(dest, filter=rooted)
            except tarfile.FilterError as e:
                raise Refused(f"{pin['url'].rsplit('/', 1)[1]}: {e}") from None
    if not (
        dest / "lib"
    ).exists():  # merged /usr, as Ubuntu 24.04: libc.so names /lib/...
        os.symlink("usr/lib", dest / "lib")


def unpack_source(pin: dict, work: Path, dest: Path, strip: int) -> None:
    """A pinned source tar (xz) unpacked into DEST, its first STRIP path components dropped."""
    with tarfile.open(fileobj=io.BytesIO(read_pinned(pin, work)), mode="r:xz") as t:
        members = []
        for m in t.getmembers():
            parts = m.name.removeprefix("./").split("/")[strip:]
            if parts and parts != [""]:
                members.append(m.replace(name="/".join(parts), deep=False))
        t.extractall(dest, members=members, filter="data")


def apply_to(src: Path, name: str, data: bytes) -> None:
    """One -p1 patch applied to the files of SRC (not a repository: git apply as patch, no fuzz)."""
    env = dict(git_env(), GIT_CEILING_DIRECTORIES=str(src.parent))
    r = subprocess.run(
        [
            "git",
            "-c",
            "core.hooksPath=" + os.devnull,
            "apply",
            "-p1",
            "--whitespace=nowarn",
            "-",
        ],
        input=data,
        cwd=src,
        env=env,
        capture_output=True,
    )
    if r.returncode != 0:
        raise Refused(
            f"{name} does not apply to Mesa: {r.stderr.decode(errors='replace').strip()[-400:]}"
        )


def lavapipe_host() -> dict[str, str]:
    """The host programs the lavapipe build runs (none of them reaches its bytes: Python runs Meson and Mako from the
    pinned wheels, ninja runs the commands, pkgconf reads the sysroot's .pc files, git applies the patches). The two libraries
    the driver takes from the host must be there too: the build runs it once (prove_driver)."""
    if sys.version_info[:2] != (3, 12):
        raise Refused(
            f"the lavapipe build runs the pinned CPython 3.12 wheels (MarkupSafe, PyYAML); this is Python "
            f"{sys.version.split()[0]}: build on Ubuntu 24.04"
        )
    out = {"python3": sys.version.split()[0]}
    for t in ("ninja", "pkgconf", "git"):
        exe = shutil.which(t)
        if exe is None:
            raise Refused(
                f"the lavapipe build needs {t} on the host (apt install {'ninja-build' if t == 'ninja' else t})"
            )
        r = subprocess.run([exe, "--version"], capture_output=True, text=True)
        out[t] = (
            (r.stdout or r.stderr).strip().splitlines()[0]
            if (r.stdout or r.stderr)
            else "?"
        )
    for so, package in DRIVER_HOST_LIBRARIES:
        try:
            ctypes.CDLL(so)
        except OSError as e:
            raise Refused(
                f"the built driver is run once, and it takes {so} from this machine, as it does from a kit's: "
                f"apt install {package} ({e})"
            ) from None
    return out


# What every built driver has to draw before it is taken: a pull request's check builds no driver, so this, SRGB_TEST and COLOUR_TEST are
# the only places that hold runtime/lavapipe/patches from 0002 on.
DRIVER_TEST = "runtime/lavapipe/tests/loop-pointer-helper"
# The covered pixel of each case. ANY: a derivative that is not promised. That is the one of what a loop gives, wrong for a pixel
# whose helper the loop left behind, and in `low`, whose helper reads nothing, also the one of the load beside the loop. In every
# other case the derivative of the load beside the loop has to be right.
ANY = None
DRIVER_CASES = {
    "steps": (10, ANY, 7, 0.5),
    "far": (42, ANY, 7, 0.5),
    "before": (10, ANY, 7, 0.5),
    "low": (10, ANY, ANY, 0.5),
    "discarded": (0, 0, 0, 0),
    "endless": (10, ANY, 7, 0.5),
    "alone": (1, 0, 0, 0.5),
    "gone": (0, 0, 0, 0),
    "again": (20, ANY, 0, 0.5),
    "list": (5, 0, 0, 0.5),
    "optional": (3, 0, 0, 0.5),
    "vertex": (15, ANY, 7, 0.5),
    "slot": (21, 0, 0, 0.5),
    "edge": (21, 0, 0, 0.5),
    "shared": (6, 0, 0, 0.5),
}
DRIVER_SHADERS = (("full.vert", ""), ("full.vert", "LIST"), ("loop.frag", ""), ("loop.frag", "LIST"), ("loop.frag", "ALONE"),
                  ("loop.frag", "GONE"), ("loop.frag", "AGAIN"), ("loop.frag", "OPTIONAL"), ("loop.frag", "SLOT"),
                  ("shared.comp", ""))
DRIVER_SECONDS = 120  # for one case, which takes a second
DRIVER_HOST_LIBRARIES = (("libLLVM.so.19.1", "libllvm19"), ("libdrm.so.2", "libdrm2"))


def run_driver_cases(program: Path, driver: Path, env: dict[str, str]) -> list[str]:
    """What PROGRAM (DRIVER_TEST, built) prints for each case on DRIVER, in ENV and nothing else of this process's environment:
    the four pixels, two rows of a covered one and its helper's, which is never written. A case that dies, hangs, prints no
    pixels or a wrong one is refused."""
    lines = []
    for case, want in DRIVER_CASES.items():
        try:
            r = subprocess.run(
                [str(program), str(driver), case],
                env=dict(env, MESA_SHADER_CACHE_DISABLE="true"),
                capture_output=True,
                text=True,
                timeout=DRIVER_SECONDS,
            )
        except subprocess.TimeoutExpired:
            raise Refused(f"the built driver hangs in {DRIVER_TEST}, case {case}") from None
        if r.returncode != 0:
            how = f"dies with signal {-r.returncode}" if r.returncode < 0 else f"fails ({r.returncode})"
            raise Refused(f"the built driver {how} in {DRIVER_TEST}, case {case}: {(r.stdout + r.stderr).strip()[-600:]}")
        got = re.search(rf"(?:^| ){case}: (\S+(?: \S+){{15}})$", r.stdout.strip())
        if not got:
            raise Refused(f"{DRIVER_TEST} prints no pixels for case {case}: {(r.stdout + r.stderr).strip()[-600:]!r}")
        pixels = [float(v) for v in got[1].split()]
        if any(w is not ANY and p != w for p, w in zip(pixels, (*want, 0, 0, 0, 0) * 2, strict=True)):
            raise Refused(f"the built driver draws {DRIVER_TEST}, case {case}, wrong: {got[1]}, and the covered pixel is {want}")
        lines.append(r.stdout.strip())
    return lines


def prove_driver(work: Path, w: Path, tc_bin: Path, driver: Path, env: dict[str, str]) -> list[str]:
    """DRIVER_TEST compiled in W/test and run on DRIVER."""
    shaders = [(shader + ("." + macro if macro else ""), shader, ["-D" + macro] if macro else []) for shader, macro in DRIVER_SHADERS]
    return run_driver_cases(driver_program(work, w, tc_bin, env, DRIVER_TEST, "test", shaders, "loop_pointer_helper_test", []), driver, env)


def driver_program(work: Path, w: Path, tc_bin: Path, env: dict[str, str], test: str, folder: str,
                   shaders: list[tuple[str, str, list[str]]], name: str, libraries: list[str]) -> Path:
    """The program of TEST, compiled with the driver build's own tools (its glslang, compiler and sysroot, Mesa's Vulkan headers) in
    W/FOLDER. SHADERS: for each NAME.h that it includes, the source and what glslang gets beside it."""
    here, out = REPO / test, fresh(w / folder)
    glslang = [str(w / "tools/usr/bin/glslangValidator"), "--quiet", "--target-env", "vulkan1.3", "-x"]
    for tool in (Path(glslang[0]), tc_bin / "clang"):
        if not os.access(tool, os.X_OK):
            raise Refused(f"the built driver cannot be checked: {test} is compiled with {tool}, which is not there")
    for made, source, words_for_it in shaders:
        words = out / (made + ".words")
        argv = [*glslang, *words_for_it, "-o", str(words), str(here / source)]
        run_build(work, f"lavapipe-{folder}-{made}", argv, out, env)
        (out / (made + ".h")).write_text("{\n" + words.read_text() + "}\n")
    program = out / name
    cc = [str(tc_bin / "clang"), f"--sysroot={w / 'sysroot'}", "-fuse-ld=lld", "-std=c11", "-Wall", "-Werror", "-O1"]
    inputs = ["-I", str(out), "-I", str(w / "src/include"), str(here / (name + ".c")), "-ldl", *libraries]
    run_build(work, "lavapipe-" + folder, [*cc, *inputs, "-o", str(program)], out, env)
    return program


# The second program holds runtime/lavapipe/patches/0003: shaders write every value of a colour into sRGB images. It compares the bytes
# with the curve itself and prints one line for each case.
SRGB_TEST = "runtime/lavapipe/tests/srgb-storage"
SRGB_SHADERS = [("full.vert", "full.vert", []), ("store.frag", "store.glsl", ["-S", "frag", "-DFRAGMENT"]),
                ("store.comp", "store.glsl", ["-S", "comp"]), ("store.back", "store.glsl", ["-S", "comp", "-DBACK"])]
SRGB_CASES = [f"{order} {how} by a {what}" for order in ("RGBA", "BGRA") for how in ("itself", "through a view") for what in ("kernel", "draw")]


def prove_srgb(work: Path, w: Path, tc_bin: Path, driver: Path, env: dict[str, str]) -> list[str]:
    """SRGB_TEST compiled in W/test-srgb and run on DRIVER: refused unless every case is right."""
    program = driver_program(work, w, tc_bin, env, SRGB_TEST, "test-srgb", SRGB_SHADERS, "srgb_storage_test", ["-lm"])
    return run_value_cases(program, driver, env, SRGB_TEST, SRGB_CASES, "does not store sRGB images")


# The third program holds runtime/lavapipe/patches/0004 to 0011, which make drawing faster and change no number: it draws the numbers beside every
# rounding point into each format that the driver packs with code of its own, resolves samples, covers pixels with triangles that share edges, and works
# out each result itself.
COLOUR_TEST = "runtime/lavapipe/tests/colour-values"
COLOUR_SHADERS = [("colour.vert", "colour.glsl", ["-S", "vert", "-DVERTEX"])] + [
    (f"colour.{made}", "colour.glsl", ["-S", "frag", f"-DKIND={kind}", f"-DBITS={bits}", *more])
    for made, kind, bits, more in (("vec4", "vec4", "", []), ("ivec4", "ivec4", "floatBitsToInt", []),
                                   ("uvec4", "uvec4", "floatBitsToUint", []), ("mixed", "vec4", "", ["-DMIXED"]), ("two", "vec4", "", ["-DTWO"]))
] + [("half.comp", "half.comp", [])]
COLOUR_CASES = [f"{kind}{how}" for how, kinds in (
    ("", ("RGBA unorm", "BGRA unorm", "RG unorm", "R unorm", "RGBA snorm", "RGBA uint", "RGBA sint", "RGBA half")),
    (" blended", ("RGBA unorm", "BGRA unorm", "RGBA sRGB", "BGRA sRGB", "RG unorm", "RGBA half")),
    (" blended with two colours", ("RGBA unorm", "RG unorm")),
    (" resolved", ("RGBA unorm", "BGRA unorm", "RGBA sRGB", "BGRA sRGB", "RGBA half")),
    ("", ("RGBA unorm resolved to the right", "RGBA unorm resolved below")),
) for kind in kinds] + [
    "every pixel once", "every sample once", "depth and stencil", "depth and stencil of samples", "exp2 of a half", "nearest half",
]


def prove_colours(work: Path, w: Path, tc_bin: Path, driver: Path, env: dict[str, str]) -> list[str]:
    """COLOUR_TEST compiled in W/test-colour and run on DRIVER: refused unless every case is right."""
    program = driver_program(work, w, tc_bin, env, COLOUR_TEST, "test-colour", COLOUR_SHADERS, "colour_values_test", ["-lm"])
    return run_value_cases(program, driver, env, COLOUR_TEST, COLOUR_CASES, "gives other colours")


def run_value_cases(program: Path, driver: Path, env: dict[str, str], test: str, cases: list[str], fault: str) -> list[str]:
    """What PROGRAM (TEST, built) prints on DRIVER: a line for each of CASES that says it is right, or the driver is refused, since it FAULT."""
    try:
        r = subprocess.run([str(program), str(driver)], env=dict(env, MESA_SHADER_CACHE_DISABLE="true"), capture_output=True, text=True,
                           timeout=DRIVER_SECONDS)
    except subprocess.TimeoutExpired:
        raise Refused(f"the built driver hangs in {test}") from None
    lines = r.stdout.splitlines()
    if r.returncode != 0 or lines != [f"{case}: right" for case in cases]:
        raise Refused(f"the built driver {fault} ({test}, exit {r.returncode}): {(r.stdout + r.stderr).strip()[-900:]}")
    return lines


# DT_RPATH and DT_RUNPATH: a search path the loader tries before the host's own. The kit's lavapipe takes libLLVM.so.19.1 and
# libdrm.so.2 from the host's search path only, so a built driver that carries either is refused.
SEARCH_PATH_TAGS = {15: "DT_RPATH", 29: "DT_RUNPATH"}
SAFE_WORK_PATH = re.compile(r"[A-Za-z0-9._/+-]+")


def search_path_tags(data: bytes) -> list[str]:
    """The DT_RPATH and DT_RUNPATH entries of DATA's dynamic segment (a 64-bit little-endian ELF, as aarch64 lavapipe is), by
    name: [] when it has none. An ELF this cannot read, or one with no dynamic segment, is refused."""
    try:
        if data[:4] != b"\x7fELF" or data[4:6] != b"\x02\x01":
            raise Refused("not a 64-bit little-endian ELF")
        (phoff,) = struct.unpack_from("<Q", data, 0x20)
        phentsize, phnum = struct.unpack_from("<HH", data, 0x36)
        found, dynamic = [], False
        for i in range(phnum):
            p_type, _, p_offset, _, _, p_filesz = struct.unpack_from("<IIQQQQ", data, phoff + i * phentsize)
            if p_type != 2:  # PT_DYNAMIC
                continue
            dynamic = True
            for off in range(p_offset, p_offset + p_filesz - 15, 16):
                tag, _ = struct.unpack_from("<qQ", data, off)
                if tag == 0:  # DT_NULL
                    break
                if tag in SEARCH_PATH_TAGS:
                    found.append(SEARCH_PATH_TAGS[tag])
    except struct.error as e:
        raise Refused(f"a truncated ELF ({e})") from None
    if not dynamic:
        raise Refused("an ELF with no dynamic segment")
    return found


def llvm_config_wrapper(sysroot: Path) -> str:
    """The llvm-config Meson runs: the sysroot's, with libLLVM named as -L DIR -l:NAME, not by its absolute path (which Meson
    would turn into a build rpath). The path is shell-quoted."""
    real = shlex.quote(f"{sysroot}/usr/lib/llvm-19/bin/llvm-config")
    return (
        "#!/bin/sh\n"
        f'{real} "$@" | '
        "sed -E 's#(^| )(/[^ ]*)/(libLLVM[^ /]*\\.so)( |$)#\\1-L\\2 -l:\\3\\4#g'\n"
    )


def meson_str(v: object) -> str:
    """V as a Meson string literal (machine files): backslash and quote escaped."""
    return "'" + str(v).replace("\\", "\\\\").replace("'", "\\'") + "'"


def native_ini(tc_bin: Path, llvm_config: Path, pkgconf: str | None) -> str:
    """Meson's native file for the lavapipe build: the pinned toolchain, the llvm-config wrapper and the host's pkgconf."""
    rows = [
        ("c", tc_bin / "clang"),
        ("cpp", tc_bin / "clang++"),
        ("c_ld", "lld"),
        ("cpp_ld", "lld"),
        ("ar", tc_bin / "llvm-ar"),
        ("nm", tc_bin / "llvm-nm"),
        ("llvm-config", llvm_config),
        ("pkg-config", pkgconf),
    ]
    return "[binaries]\n" + "".join(f"{k} = {meson_str(v)}\n" for k, v in rows)


def build_lavapipe(work: Path, tc_bin: Path) -> tuple[Path, dict]:
    """libvulkan_lvp.so from lavapipe.lock.json's pins, built in WORK/lavapipe (made new). Every path of the work
    folder is mapped out of what is compiled, and the sysroot is the compiler's own, so Meson leaves no build rpath: the
    same bytes from any work folder (MEASURED 2026-12-18, kit 4.38.47: two folders on a lab and a fresh Ubuntu 24.04 VM)."""
    lv = lavapipe_lock()
    host = lavapipe_host()
    for t in ("clang", "clang++", "ld.lld", "llvm-ar", "llvm-nm", "llvm-objcopy"):
        if not (tc_bin / t).is_file():
            raise Refused(
                f"the toolchain has no {t} in {tc_bin}: run build_ours.py toolchain"
            )
    w = fresh(work / "lavapipe")
    if not SAFE_WORK_PATH.fullmatch(str(w)):
        raise Refused(
            f"the work folder {work} has a character outside A-Z a-z 0-9 . _ / + -: the lavapipe build passes its path in "
            "Meson's c_args, which split on spaces; use a plain path"
        )
    src, sysroot, tools, py = w / "src", w / "sysroot", w / "tools", w / "py"
    unpack_source(lv["mesa"]["orig"], work, src, 1)
    unpack_source(lv["mesa"]["debian"], work, src, 0)
    series = [
        n.strip()
        for n in (src / "debian/patches/series").read_text().splitlines()
        if n.strip() and not n.lstrip().startswith("#")
    ]
    for n in series:
        apply_to(src, f"debian/patches/{n}", read_regular(src / "debian/patches" / n))
    ours = series_patches(REPO / lv["patches"])
    for n, d in ours:
        apply_to(src, f"{lv['patches']}/{n}", d)
    unpack_debs(lv["sysroot"], work, sysroot)
    unpack_debs(lv["tools"], work, tools)
    fresh(py)
    for pin in lv["wheels"]:
        import zipfile

        with zipfile.ZipFile(io.BytesIO(read_pinned(pin, work))) as z:
            for n in z.namelist():
                safe_rel(n.removesuffix("/"))  # a folder entry ends in /
            z.extractall(py)
    # python3 on the build's PATH is this interpreter (Mesa's generators run as python3, with the wheels on PYTHONPATH)
    bindir = w / "bin"
    bindir.mkdir()
    os.symlink(sys.executable, bindir / "python3")
    meson = bindir / "meson"
    meson.write_text(
        f"#!{sys.executable}\nimport sys\nfrom mesonbuild.mesonmain import main\nsys.exit(main())\n"
    )
    meson.chmod(0o755)
    # llvm-config names libLLVM by absolute path, which Meson would turn into a build rpath: -L DIR -l:NAME instead
    llvm_config = w / "llvm-config"
    llvm_config.write_text(llvm_config_wrapper(sysroot))
    llvm_config.chmod(0o755)
    (w / "native.ini").write_text(native_ini(tc_bin, llvm_config, shutil.which("pkgconf")))
    env = {
        "PATH": f"{bindir}:{tools / 'usr/bin'}:/usr/bin:/bin",
        "HOME": str(w),
        "LC_ALL": "C.UTF-8",
        "TZ": "UTC",
        "SOURCE_DATE_EPOCH": "0",
        "PYTHONPATH": str(py),
        "PYTHONDONTWRITEBYTECODE": "1",
        "M4": str(tools / "usr/bin/m4"),
        "BISON_PKGDATADIR": str(tools / "usr/share/bison"),
        "PKG_CONFIG_SYSROOT_DIR": str(sysroot),
        "PKG_CONFIG_LIBDIR": f"{sysroot}/usr/lib/aarch64-linux-gnu/pkgconfig:{sysroot}/usr/share/pkgconfig",
    }
    flags = f"--sysroot={sysroot} -ffile-prefix-map={w}/="
    links = f"--sysroot={sysroot} -Wl,--build-id=sha1"
    run_build(
        work,
        "lavapipe-setup",
        [
            str(meson),
            "setup",
            "build",
            "src",
            "--native-file",
            "native.ini",
            *lv["meson_options"],
            f"-Dc_args={flags}",
            f"-Dcpp_args={flags}",
            f"-Dc_link_args={links}",
            f"-Dcpp_link_args={links}",
        ],
        w,
        env,
    )
    run_build(
        work, "lavapipe", [shutil.which("ninja") or "ninja", "-C", "build"], w, env
    )
    run_build(
        work,
        "lavapipe-install",
        [
            str(meson),
            "install",
            "-C",
            "build",
            "--destdir",
            str(w / "dest"),
            "--no-rebuild",
        ],
        w,
        env,
    )
    so = w / "dest/usr/lib/aarch64-linux-gnu" / lv["output"]
    if not so.is_file():
        raise Refused(f"the lavapipe build installed no {so}")
    out = w / lv["output"]
    run_build(
        work,
        "lavapipe-strip",
        [str(tc_bin / "llvm-objcopy"), "--strip-all", str(so), str(out)],
        w,
        env,
    )
    if str(w).encode() in read_regular(out):
        raise Refused(f"{out} names the work folder {w}: the build is not reproducible")
    if tags := search_path_tags(read_regular(out)):
        raise Refused(
            f"{out} carries {' and '.join(tags)}: the kit's lavapipe takes libLLVM.so.19.1 and libdrm.so.2 from the host's "
            "own search path only"
        )
    drawn = prove_driver(work, w, tc_bin, out, env)
    stored = prove_srgb(work, w, tc_bin, out, env)
    coloured = prove_colours(work, w, tc_bin, out, env)
    rec = {
        "lock_sha256": sha_bytes(read_regular(LAVAPIPE_LOCK)),
        "mesa": {k: lv["mesa"][k]["sha256"] for k in ("orig", "debian")},
        "series": series,
        "patches": {n: sha_bytes(d) for n, d in ours},
        "sysroot": {p["url"].rsplit("/", 1)[1]: p["sha256"] for p in lv["sysroot"]},
        "tools": {p["url"].rsplit("/", 1)[1]: p["sha256"] for p in lv["tools"]},
        "wheels": {p["url"].rsplit("/", 1)[1]: p["sha256"] for p in lv["wheels"]},
        "meson_options": lv["meson_options"],
        "host": host,
        "drawn": drawn,
        "stored": stored,
        "coloured": coloured,
    }
    say(stage="built", file=lv["output"], sha256=sha_bytes(read_regular(out)))
    return out, rec


def lavapipe_only(work: Path) -> dict:
    """`build_ours.py lavapipe`: the driver alone into WORK/lavapipe-out with lavapipe.json (no SDK; not for derive)."""
    clang, _, tc_rec = checked_toolchain(work)
    for p in lavapipe_pins(lavapipe_lock()):
        read_pinned(p, work)
    path, rec = build_lavapipe(work, clang.parent)
    outdir = fresh(work / "lavapipe-out")
    data = read_regular(path)
    (outdir / path.name).write_bytes(data)
    pin = pins().get(path.name)
    rec = dict(
        rec,
        output={
            "sha256": sha_bytes(data),
            "size": len(data),
            "pin": pin,
            "equal_to_pin": sha_bytes(data) == pin,
        },
        toolchain=tc_rec["digest"],
    )
    (outdir / "lavapipe.json").write_text(
        json.dumps(rec, indent=1, sort_keys=True) + "\n"
    )
    say(
        stage="lavapipe",
        out=str(outdir / path.name),
        sha256=rec["output"]["sha256"],
        equal_to_pin=rec["output"]["equal_to_pin"],
    )
    return rec


# ---------------------------------------------------------------------------------------------------- build


def check_sdk(sdk: Path) -> dict:
    di = load_derive_inputs()
    if not (sdk / "usr/lib").is_dir():
        raise Refused(f"{sdk} is not a simulator SDK (no usr/lib)")
    got, want = di.sdk_version(sdk), di.sdk_link_version()
    if got != want:
        raise Refused(
            f"the dylibs link against the iPhoneSimulator {want} SDK; {sdk} is {got or 'of no stated version'}"
        )
    return {
        "version": got,
        "sdk_settings_sha256": sha_bytes(read_regular(sdk / "SDKSettings.json")),
    }


def pins() -> dict[str, str]:
    """The derive spec's pin of each file we build (the dylibs and lavapipe), by file name."""
    spec = json.loads(read_regular(SPEC))
    return {
        rel.rsplit("/", 1)[1]: src["sha256"]
        for rel, src in spec["ours"].items()
        if "build" in src
    }


def build(work: Path, sdk: Path, layer_stamp: bool = False) -> dict:
    lock_bytes = read_regular(
        LOCK
    )  # one read: parsed here, staged for build.sh's stamp
    lk = json.loads(lock_bytes)
    sdk = sdk.resolve()
    sdk_rec = check_sdk(sdk)
    clang, ld, tc_rec = checked_toolchain(work)
    inputs, trees = checked_inputs(work)
    tree_src = {
        "indium-metal": read_tree(
            INDIUM_SRC,
            [n for n in INDIUM_TREE]
            + sorted(n for n in os.listdir(INDIUM_SRC) if n.endswith(".h")),
        ),
        "guards": read_tree(GUARDS_SRC),
    }
    # build.sh's layer stamp covers indium-patches/ too: the copy checked against the fetch, not a second read
    tree_src["indium-metal"].update(
        {f"indium-patches/{n}": d for n, d in trees.pop("indium-patches").items()}
    )
    b = fresh(work / "build")
    modes = {"build.sh": 0o755}
    write_tree(b / "src/indium-metal", tree_src["indium-metal"], modes)
    write_tree(b / "src/guards", tree_src["guards"], {"build_guard.sh": 0o755})
    write_tree(b / "src", {"ours.lock.json": lock_bytes})
    for n, files in trees.items():
        write_tree(b / "inputs" / n, files)
    tools = {"CLANG": str(clang), "LD": str(ld), "SDK": str(sdk)}
    built: dict[str, Path] = {}
    for name, d in sorted(lk["dylibs"].items()):
        if d["kind"] == "indium":
            out = b / "indium"
            env = dict(
                os.environ,
                **tools,
                INDIUM=str(b / "inputs/indium"),
                OUT=str(out),
                VKINC=str(b / "inputs/vulkan"),
                ELFINC=str(b / "inputs/elfcalls"),
                LLVMINC=str(b / "inputs/llvm"),
                LAYER_STAMP="checked" if layer_stamp else "0",
                OURS_LOCK=str(b / "src/ours.lock.json"),
                INSTALL_NAME=d["install_name"],
            )
            run_build(
                work, name, ["bash", str(b / "src/indium-metal/build.sh")], b, env
            )
            built[name] = out / name
        elif d["kind"] == "guard":
            out = b / "guards" / name
            out.parent.mkdir(exist_ok=True)
            run_build(
                work,
                name,
                [
                    "bash",
                    "build_guard.sh",
                    d["source"],
                    d["install_name"],
                    str(out),
                    *d["extra"],
                ],
                b / "src/guards",
                dict(os.environ, **tools),
            )
            built[name] = out
        else:  # a re-export stub; -o names a path with a folder (ld64 gives another UUID for a bare file name)
            out = b / "stub" / name
            out.parent.mkdir(exist_ok=True)
            di = load_derive_inputs()
            run_build(
                work,
                name,
                [
                    str(ld),
                    "-dylib",
                    "-arch",
                    "arm64",
                    "-platform_version",
                    "ios-simulator",
                    "15.1",
                    di.sdk_link_version(),
                    "-syslibroot",
                    str(sdk),
                    "-install_name",
                    d["install_name"],
                    "-reexport_framework",
                    d["framework"],
                    "-o",
                    str(out),
                ],
                b,
                dict(os.environ),
            )
            built[name] = out
    lvp_path, lvp_rec = build_lavapipe(work, clang.parent)
    built[lavapipe_lock()["output"]] = lvp_path
    pin = pins()
    outdir = fresh(work / "out")
    outputs = {}
    for name, p in sorted(built.items()):
        data = read_regular(p)
        (outdir / name).write_bytes(data)
        outputs[name] = {
            "sha256": sha_bytes(data),
            "size": len(data),
            "pin": pin.get(name),
            "equal_to_pin": sha_bytes(data) == pin.get(name),
        }
    rec = {
        "format": FORMAT,
        "script_sha256": sha_bytes(read_regular(Path(__file__))),
        "lock_sha256": sha_bytes(lock_bytes),
        "spec_sha256": sha_bytes(read_regular(SPEC)),
        "sdk": sdk_rec,
        "toolchain": tc_rec,
        "inputs": {"indium": inputs["indium"], "headers": inputs["headers"]},
        "lavapipe": lvp_rec,
        "tree_sources": {
            n: {"files": listing(f), "digest": digest(listing(f))}
            for n, f in tree_src.items()
        },
        "outputs": outputs,
        "layer_stamp": layer_stamp,
    }
    (outdir / "build-ours.json").write_text(
        json.dumps(rec, indent=1, sort_keys=True) + "\n"
    )
    for name, o in outputs.items():
        say(
            stage="built",
            file=name,
            sha256=o["sha256"],
            pin=o["pin"],
            equal_to_pin=o["equal_to_pin"],
        )
    return rec


def run_build(
    work: Path, name: str, argv: list[str], cwd: Path, env: dict[str, str]
) -> None:
    log = work / "logs" / f"build-{name}.log"
    log.parent.mkdir(exist_ok=True)
    with open(log, "w") as o:
        r = subprocess.run(argv, cwd=cwd, env=env, stdout=o, stderr=subprocess.STDOUT)
    if r.returncode != 0:
        tail = log.read_text(errors="replace").strip()[-600:]
        raise Refused(f"building {name} failed ({r.returncode}); {log}:\n{tail}")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    for c in ("toolchain", "fetch", "build", "lavapipe"):
        s = sub.add_parser(c)
        s.add_argument(
            "--work", help="the work folder (or FROSTLINE_OURS_WORK); no default"
        )
        if c == "toolchain":
            s.add_argument("--jobs", type=int, default=os.cpu_count() or 4)
            s.add_argument(
                "--keep",
                action="store_true",
                help="keep a toolchain that is still the lock's and unchanged (checked as build does); build it otherwise",
            )
        if c == "build":
            s.add_argument(
                "--sdk",
                type=Path,
                required=True,
                help="your iPhoneSimulator.sdk (Apple's; the version the runtime descriptor names)",
            )
            s.add_argument(
                "--layer-stamp",
                action="store_true",
                help="stamp the Indium layer with its sources' digest, for `labctl overlay --indium-layer` "
                "(derive refuses a stamped build)",
            )
    a = p.parse_args(argv)
    try:
        w = work_dir(a.work)
        hold_work(w)
        if a.cmd == "toolchain":
            try:
                if not a.keep:
                    raise Refused("rebuild asked")
                checked_toolchain(w)
                say(stage="toolchain", kept=str(w / "toolchain"))
            except Refused:
                toolchain(w, a.jobs)
        elif a.cmd == "fetch":
            fetch(w)
        elif a.cmd == "lavapipe":
            lavapipe_only(w)
        else:
            build(w, a.sdk, a.layer_stamp)
    except Refused as e:
        print(f"build_ours: refused: {e}", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
