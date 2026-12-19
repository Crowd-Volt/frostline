#!/usr/bin/env python3
"""Derive the kit build's Apple-derived inputs from your own iOS runtime (and, for XCTest, your own simulator SDK).

  derive_inputs.py fetch  --cache DIR
  derive_inputs.py derive --runtime RUNTIMEROOT --out DIR --cache DIR [--sdk iPhoneSimulator.sdk --native-build DIR | --xct omit]
                          --ours BUILT [--ours-not-release]
  derive_inputs.py spec   --kit IMPORT_ONLY_KIT --sealed SEALED_KIT --ours-build BUILT --out canon/stack/derive-spec
                          (maintainers, per release; BUILT = the train's build_ours.py out folder)
  derive_inputs.py repin  --ours-build BUILT [--spec canon/stack/derive-spec]
                          (our dylibs' pins set to BUILT's, when a train stops because its sources build other bytes)

The kit holds no Apple file. It holds layouts: for each input tree the path, mode, time and source of every entry
(canon/stack/derive-spec, the kit's derive/ folder). In the committed spec every sha256 of a runtime file is a token
(@L<n>@ or @U<n>@, n its row in the runtime's canonical inventory), as in the import-only kit (kit_variant.py).

`derive` checks RUNTIMEROOT by the runtime's fingerprint (the runtime descriptor's pins.base_layer.inventory_sha256, the
check `frostline setup --import-from` runs), then puts the hashes back from that runtime, and writes OUT in the shape of the
kit build's inputs file (`derived`, format frostline-kit-inputs-1):

  OUT/derive.json                          what was derived, from what (fingerprint, spec digest, script digest)
  OUT/runtime-base/inventory.jsonl.xz      the runtime's canonical inventory (the rows the fingerprint hashes)
  OUT/<tree>/layout.json                   the kit's derive/<name>/layout.json, hashes put back
  OUT/<tree>/files/...                     the kit's derive/<name>/files/: the Frostline-made entries of that tree
  OUT/<tree>/tree/                         the tree itself, every file checked by sha256 while it is copied
  OUT/<tree>/derive.json                   per folder: runtime build, fingerprint, and the sha256 of every file written
  OUT/runtime-combined/                    layout.json and receipt.template.json (the kit's derive/runtime/)
  OUT/runtime-transfer/                    receipt.json and manifest.jsonl (the kit's infra/runtime-transfer/)
  OUT/xct/libFrostlineXCTConfig2.dylib     the XCTest helper, built from stack/xct with your SDK (build_xct_helper.sh)

where <tree> is additions, additions-car, additions-glass, additions-xct, or resource-inputs/{coreglyphs,extra-fonts,font,
icu,textinputui}. additions-xct has no tree/: its XCTest files come from each user's own Xcode, so frostline setup derives
that tree on the user's machine. Frostline's own files come from the repository (canon/stack/derive-spec/ours, the
capabilities record), from two pinned Ubuntu packages (the Vulkan loader and Mesa lavapipe), which `fetch` downloads into
the cache, and from a build of our dylibs; `derive` itself downloads nothing.

Our dylibs are pinned in the spec by sha256 only: the tree carries no built binary (they link against the Apple SDK), so
`derive` needs `--ours BUILT` (BUILT = build_ours.py's out folder, with its build-ours.json) and refuses without it. Each
one is read once and checked against that record, and taken only when it equals its pin: the kit then has the release's bytes, and derive.json's `ours` says "built, equal to
the release's pins". A build that differs from a pin is refused, unless `--ours-not-release`: then the built files go into
the trees, the receipts that list them are rewritten to their sha256 and size, and derive.json's `ours` says "built locally,
not the release's" in the top derive.json and in every folder's (differs_from_release names every built file that is not its
pin and every sealed receipt and layout that changed). A release never takes that route.

It refuses, naming what it wants and what it got: a runtime of another build, a runtime whose fingerprint differs, a
runtime that lacks a file a layout needs, an SDK of another version, an output folder inside the repository or not empty,
a spec file that differs from its pin, and a cache without the pinned packages.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import io
import json
import lzma
import os
import plistlib
import posixpath
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

HERE = Path(__file__).resolve().parent
STACK = HERE.parent
REPO = STACK.parents[1]
SPEC = STACK / "derive-spec"
FORMAT = "frostline-derived-1"
SPEC_FORMAT = "frostline-derive-spec-2"
# what a spec file's leading bytes say it is when it is no text file: a Mach-O (either byte order, 32 or 64 bit) or a fat
# (universal) binary; any NUL in the first 8 KiB is binary too
BINARY_MAGIC = (b"\xfe\xed\xfa\xce", b"\xce\xfa\xed\xfe", b"\xfe\xed\xfa\xcf", b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca")
# kit derive/<name> -> the folder under OUT (the inputs file's `derived` layout)
TREES = {
    "additions": "additions",
    "additions-car": "additions-car",
    "additions-glass": "additions-glass",
    "additions-xct": "additions-xct",
    "coreglyphs": "resource-inputs/coreglyphs",
    "extra-fonts": "resource-inputs/extra-fonts",
    "font": "resource-inputs/font",
    "icu": "resource-inputs/icu",
    "textinputui": "resource-inputs/textinputui",
}
NO_TREE = {
    "additions-xct"
}  # its Xcode files are each user's own (frostline setup derives the tree)
COMBINED = (
    "runtime-combined"  # the kit's derive/runtime: layout.json, receipt.template.json
)
TRANSFER = (
    "runtime-transfer"  # the kit's infra/runtime-transfer: receipt.json, manifest.jsonl
)


class Refused(Exception):
    """A refusal: the message says what was wanted and what was found."""


def load(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise Refused(f"cannot load {path}")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 22), b""):
            h.update(block)
    return h.hexdigest()


def say(**kw: object) -> None:
    print(json.dumps(kw), flush=True)


def inside(path: Path, top: Path) -> bool:
    try:
        path.relative_to(top)
        return True
    except ValueError:
        return False


# ---------------------------------------------------------------------------------------------------- the spec


def binary(data: bytes) -> bool:
    """True when DATA is no text file: a Mach-O or fat binary by its magic, or anything with a NUL in its first 8 KiB"""
    return data.startswith(BINARY_MAGIC) or b"\0" in data[:8192]


def read_spec(spec_dir: Path) -> dict:
    """spec.json, with every file it pins checked (a changed spec file is refused, not used). The spec carries text only:
    a file whose bytes are a binary (a Mach-O, a fat binary, anything with a NUL) is refused whatever its name, and every
    Frostline file the spec carries (`spec`) is one of the files it pins. Our dylibs are pinned as built ({"build": NAME})."""
    p = spec_dir / "spec.json"
    if not p.is_file():
        raise Refused(f"no derive spec at {spec_dir} (spec.json missing)")
    spec = json.loads(p.read_text())
    if spec.get("format") != SPEC_FORMAT:
        raise Refused(
            f"{p}: format {spec.get('format')!r}, this script reads {SPEC_FORMAT}"
        )
    for rel, digest in sorted(spec["files"].items()):
        f = spec_dir / rel
        if not f.is_file():
            raise Refused(f"derive spec file {rel} is missing")
        data = f.read_bytes()
        if sha_bytes(data) != digest:
            raise Refused(f"derive spec file {rel} differs from its pin in spec.json")
        if binary(data):
            raise Refused(
                f"derive spec file {rel} is a binary: the spec carries no built file (pin it as built, {{\"build\": NAME}})"
            )
    loose = sorted(r for r, s in spec["ours"].items() if "spec" in s and s["spec"] not in spec["files"])
    if loose:
        raise Refused(f"{p}: {', '.join(loose)} come from spec files spec.json does not pin")
    return spec


def built_dylibs(spec: dict) -> list[str]:
    """The tree paths of our dylibs: pinned by sha256 in the spec, their bytes only from a build (build_ours.py)"""
    return sorted(rel for rel, src in spec["ours"].items() if "build" in src)


def ours_bytes(spec: dict, spec_dir: Path, cache: Path, rel: str, built: dict[str, bytes] | None = None) -> bytes:
    """A Frostline-made file of a tree (rel inside the tree), from where spec.json's `ours` says, checked by its pin; or the
    built file `read_ours_build` checked (BUILT)."""
    src = spec["ours"].get(rel)
    if src is None:
        raise Refused(f"the spec names no source for the Frostline file {rel}")
    if built is not None and rel in built:
        return built[rel]
    if "build" in src:
        raise Refused(
            f"{rel} is built, not carried: build our dylibs (canon/stack/kit/build_ours.py) and derive with --ours DIR/out"
        )
    if "tree" in src:
        data = (REPO / src["tree"]).read_bytes()
    elif "spec" in src:
        data = (spec_dir / src["spec"]).read_bytes()
    else:
        data = deb_member(cache, spec["packages"][src["package"]], src["member"])
    if sha_bytes(data) != src["sha256"]:
        raise Refused(
            f"{rel}: its source ({json.dumps({k: v for k, v in src.items() if k != 'sha256'})}) does not hash as pinned"
        )
    return data


OURS_BUILD_FORMAT = "frostline-ours-build-1"
LAYER_STAMP_MARK = b"fl-layer-sources:"  # runtime/indium-metal/build.sh's stamp
BUILT_EQUAL, BUILT_NOT_RELEASE = "built, equal to the release's pins", "built locally, not the release's"


def regular_bytes(path: Path) -> bytes:
    """A regular file's bytes, read once through one descriptor; a symlink or any other kind of entry is refused."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)  # NONBLOCK: a FIFO is refused, not waited on
    except OSError as e:
        raise Refused(f"{path}: cannot be read as a regular file ({e.strerror})") from None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise Refused(f"{path} is not a regular file")
        with os.fdopen(fd, "rb", closefd=False) as f:
            return f.read()
    finally:
        os.close(fd)


def read_ours_build(folder: Path, spec: dict, not_release: bool) -> tuple[dict[str, bytes], dict]:
    """--ours FOLDER: every built file of the spec's `ours` (our dylibs and lavapipe), from build_ours.py's out folder, by its tree path. Each file is read
    once and must hash as build-ours.json says; each must equal its pin unless NOT_RELEASE. A dylib the build lacks is
    refused (never taken from the pins instead). Returns (bytes by tree path, derive.json's `ours`)."""
    try:
        record_raw = regular_bytes(folder / "build-ours.json")
        record = json.loads(record_raw)
    except (Refused, ValueError) as e:
        raise Refused(f"--ours {folder}: no readable build-ours.json ({e})") from None
    if record.get("format") != OURS_BUILD_FORMAT:
        raise Refused(f"--ours {folder}: build-ours.json is not {OURS_BUILD_FORMAT}")
    if record.get("layer_stamp") is not False:
        raise Refused(f"--ours {folder}: a build for labctl's overlay (--layer-stamp), not for a kit; build again without it")
    outputs = record.get("outputs", {})
    built: dict[str, bytes] = {}
    files: dict[str, dict] = {}
    differs = []
    for rel, src in sorted(spec["ours"].items()):
        if "build" not in src:
            continue
        name = src["build"]
        if name not in outputs:
            raise Refused(f"--ours {folder}: the build has no {name}")
        data = regular_bytes(folder / name)
        if LAYER_STAMP_MARK in data:  # whatever the record says: a stamped layer is labctl's overlay, never a kit's
            raise Refused(f"--ours {folder}: {name} carries a layer stamp (a build for labctl's overlay), not for a kit")
        got = sha_bytes(data)
        if got != outputs[name].get("sha256"):
            raise Refused(f"--ours {folder}: {name} hashes {got[:12]}, build-ours.json says {str(outputs[name].get('sha256'))[:12]}")
        if got != src["sha256"]:
            differs.append(name)
            if not not_release:
                raise Refused(
                    f"--ours {folder}: {name} was built as {got[:12]}, the release's pin is {src['sha256'][:12]}: a build of "
                    "other sources. Build from the release's sources, or pass --ours-not-release (the kit's record "
                    "then says so)"
                )
        built[rel] = data
        files[rel] = {"sha256": got, "pin": src["sha256"], "from": "built"}
    extra = sorted(set(outputs) - {r.rsplit("/", 1)[1] for r in built})
    if extra:
        raise Refused(f"--ours {folder}: build-ours.json names files the spec does not: {', '.join(extra)}")
    return built, {
        "source": BUILT_NOT_RELEASE if differs else BUILT_EQUAL,
        "differ_from_pins": differs,
        "files": files,
        "build_record_sha256": sha_bytes(record_raw),
        "build_record": record,
    }


def rewrite_receipt(data: bytes, built: dict[str, bytes], spec: dict) -> bytes:
    """A tree receipt with the rows of the built files that differ from their pins set to their sha256 and size."""
    changed = {rel.removeprefix("resources/"): b for rel, b in built.items() if sha_bytes(b) != spec["ours"][rel]["sha256"]}
    if not changed:
        return data
    receipt = json.loads(data)
    for row in receipt.get("resources", []):
        b = changed.get(row.get("relative"))
        if b is not None:
            row["sha256"], row["size"] = sha_bytes(b), len(b)
            row["origin"] = row.get("origin", "") + f" ({BUILT_NOT_RELEASE}: build_ours.py, {sha_bytes(b)[:12]})"
    return (json.dumps(receipt, indent=1, sort_keys=True) + "\n").encode()


# ---------------------------------------------------------------------------------------------------- pinned packages


def deb_path(cache: Path, pkg: dict) -> Path:
    return cache / "derive-inputs" / pkg["file"]


def fetch(cache: Path, spec: dict) -> None:
    """Download the pinned Ubuntu packages into CACHE (sha256 and size checked; a good copy already there is kept)."""
    for name, pkg in sorted(spec["packages"].items()):
        p = deb_path(cache, pkg)
        if p.is_file() and sha(p) == pkg["sha256"]:
            say(stage="fetch", package=name, cached=str(p))
            continue
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".part")
        with urllib.request.urlopen(pkg["url"], timeout=120) as r, open(tmp, "wb") as o:  # noqa: S310 (a pinned https URL)
            shutil.copyfileobj(r, o)
        if tmp.stat().st_size != pkg["bytes"] or sha(tmp) != pkg["sha256"]:
            tmp.unlink()
            raise Refused(
                f"{pkg['url']} did not give the pinned file (sha256 {pkg['sha256'][:12]}, {pkg['bytes']} bytes)"
            )
        os.replace(tmp, p)
        say(stage="fetch", package=name, path=str(p))


def ar_members(data: bytes) -> dict[str, bytes]:
    """The members of a Debian package (an `ar` archive)."""
    if not data.startswith(b"!<arch>\n"):
        raise Refused("not a Debian package (no ar header)")
    out, i = {}, 8
    while i + 60 <= len(data):
        head = data[i : i + 60]
        name = head[:16].decode().strip().rstrip("/")
        size = int(head[48:58].decode().strip())
        out[name] = data[i + 60 : i + 60 + size]
        i += 60 + size + (size & 1)
    return out


def deb_member(cache: Path, pkg: dict, member: str) -> bytes:
    """One file of a cached pinned package (data.tar.zst read with the zstd tool: Python 3.12 has no zstd)."""
    p = deb_path(cache, pkg)
    if not p.is_file() or sha(p) != pkg["sha256"]:
        raise Refused(
            f"the cache {cache} lacks {pkg['file']} (sha256 {pkg['sha256'][:12]}): run derive_inputs.py fetch --cache {cache}"
        )
    members = ar_members(p.read_bytes())
    tar_name = next((n for n in members if n.startswith("data.tar")), None)
    if tar_name is None:
        raise Refused(f"{p.name} has no data.tar member")
    raw = members[tar_name]
    if tar_name.endswith(".zst"):
        if shutil.which("zstd") is None:
            raise Refused(
                "reading the pinned Ubuntu packages needs the zstd tool (apt install zstd)"
            )
        raw = subprocess.run(
            ["zstd", "-dc"], input=raw, capture_output=True, check=True
        ).stdout
    with tarfile.open(
        fileobj=io.BytesIO(raw)
    ) as t:  # data.tar.xz and .gz open as they are
        for name in (member, "./" + member):
            try:
                info = t.getmember(name)
            except KeyError:
                continue
            # a library's soname link: the file it names, in the same folder (joined as text: Path drops the ./ every name has)
            while info.issym():
                info = t.getmember(
                    posixpath.join(posixpath.dirname(info.name), info.linkname)
                )
            f = t.extractfile(info)
            if f is not None:
                return f.read()
    raise Refused(f"{p.name} has no {member}")


# ---------------------------------------------------------------------------------------------------- the runtime


def sdk_link_version() -> str:
    """The iPhoneSimulator SDK version the helpers link against (the default runtime descriptor's sdk.link_sdk_version)."""
    rd = load("runtime_descriptor_di", STACK / "runtimes/runtime_descriptor.py")
    return rd.load_descriptor()["runtime"]["sdk"]["link_sdk_version"]


def descriptor_row() -> dict:
    """The default runtime's setup row (frostline_setup.BUILDS): build, version, fingerprint pin."""
    setup = load("frostline_setup_di", STACK / "tools/frostline_setup.py")
    return setup.BUILDS[setup.DEFAULT_KEY]


def system_build(runtime: Path) -> tuple[str | None, str | None]:
    p = runtime / "System/Library/CoreServices/SystemVersion.plist"
    if not p.is_file() or p.is_symlink():
        raise Refused(
            f"{runtime} is not a RuntimeRoot (no System/Library/CoreServices/SystemVersion.plist): pass the RuntimeRoot "
            "folder inside the .simruntime (Contents/Resources/RuntimeRoot), or the one frostline setup installed"
        )
    sv = plistlib.loads(p.read_bytes())
    return sv.get("ProductVersion"), sv.get("ProductBuildVersion")


def check_runtime(
    runtime: Path, row: dict, jobs: int, base_layer: Path
) -> tuple[str, list]:
    """The runtime's fingerprint check (frostline_setup.inspect_import), then its inventory rows' hashes in row order."""
    version, build = system_build(runtime)
    if build != row["build"] or version != row["version"]:
        raise Refused(
            f"this kit build wants the iOS {row['version']} ({row['build']}) simulator runtime; {runtime} is iOS {version} ({build})"
        )
    pin = row.get("inventory_sha256")
    if not pin:
        raise Refused(f"the tree pins no fingerprint for the {row['build']} runtime")
    # the fingerprint `frostline setup --import-from` checks (base_layer.tree_inventory), read here without its owner rule:
    # the runtime setup installed belongs to the service account, and this only reads it
    t0 = time.monotonic()
    m = load("frostline_base_layer_di", base_layer)
    inventory, digest = m.tree_inventory(runtime, jobs)
    if digest != pin:
        raise Refused(
            f"{runtime} is iOS {version} ({build}) but differs from the runtime this kit is built for (fingerprint {digest[:12]}, "
            f"expected {pin[:12]}; {len(inventory):,} entries): copy it again from Apple's .dmg, or use the one frostline setup installed"
        )
    say(
        stage="runtime",
        build=build,
        fingerprint=digest,
        entries=len(inventory),
        seconds=round(time.monotonic() - t0, 1),
    )
    return digest, inventory


# ---------------------------------------------------------------------------------------------------- derive


def check_out(out: Path) -> Path:
    out = out.resolve()
    if inside(out, REPO) or inside(REPO, out):
        raise Refused(
            f"the output folder {out} is inside the repository {REPO} (or holds it): derived files are Apple's and never go in a checkout"
        )
    if out.exists() and any(out.iterdir()):
        raise Refused(
            f"the output folder {out} is not empty: give a new or empty folder"
        )
    return out


def sdk_version(sdk: Path) -> str | None:
    for name in ("SDKSettings.json", "SDKSettings.plist"):
        p = sdk / name
        if p.is_file():
            d = (
                json.loads(p.read_text())
                if name.endswith(".json")
                else plistlib.loads(p.read_bytes())
            )
            return str(d.get("Version") or "") or None
    return None


def check_sdk(sdk: Path | None, native: Path | None, xct: str) -> dict[str, str] | None:
    """The XCTest helper's tools (build_xct_helper.sh's XCT_* variables), or None for a kit without XCTest support."""
    if xct == "omit":
        return None
    if sdk is None:
        raise Refused(
            "the XCTest helper needs your Xcode simulator SDK (--sdk .../iPhoneSimulator.sdk); or --xct omit for a kit without XCTest support"
        )
    if not (sdk / "usr/lib").is_dir():
        raise Refused(f"{sdk} is not a simulator SDK (no usr/lib)")
    got, want = sdk_version(sdk), sdk_link_version()
    if got != want:
        raise Refused(
            f"the XCTest helper links against the iPhoneSimulator {want} SDK; {sdk} is {got or 'of no stated version'}"
        )
    env = {"XCT_SDK": str(sdk)}
    if native is not None:
        env["XCT_CLANG"] = str(
            native / "tools/swift-6.3.3-RELEASE-ubuntu24.04-aarch64/usr/bin/clang"
        )
        env["XCT_LD"] = str(native / "tools/build-cctools/ld64/src/ld/ld")
    for k in ("XCT_CLANG", "XCT_LD"):
        v = env.get(k) or os.environ.get(k)
        if not v or not os.access(v, os.X_OK):
            raise Refused(
                f"no {k} tool (pass --native-build DIR with the pinned Swift 6.3.3 clang and cctools ld, or set {k})"
            )
        env[k] = v
    return env


def layer_check(entries: list, by_path: dict, name: str) -> None:
    """Every runtime-sourced entry: the file is in this runtime at its path, with the hash the layout now names."""
    missing, wrong = [], []
    for e in entries:
        src = e.get("src") or ""
        if not src.startswith("layer:"):
            continue
        got = by_path.get(src[6:])
        want = e.get("h") or e.get("sha256")
        if got is None:
            missing.append(src[6:])
        elif got != want:
            wrong.append(src[6:])
    if missing:
        raise Refused(
            f"{name}: the runtime lacks {len(missing)} file(s) the layout needs, first: {', '.join(missing[:3])}"
        )
    if wrong:
        raise Refused(
            f"{name}: {len(wrong)} runtime file(s) differ from the layout, first: {', '.join(wrong[:3])}"
        )


def compact(d: dict) -> bytes:
    """A layout as make_kit412.py writes it."""
    return (json.dumps(d, separators=(",", ":")) + "\n").encode()


class Writer:
    """Writes OUT and records every file's sha256 per folder (that folder's derive.json)."""

    def __init__(self, out: Path) -> None:
        self.out = out
        self.records: dict[str, dict[str, str]] = {}

    def put(self, folder: str, rel: str, data: bytes) -> None:
        p = self.out / folder / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        self.records.setdefault(folder, {})[rel] = sha_bytes(data)


def derive_tree(
    name: str,
    spec: dict,
    spec_dir: Path,
    hydrate: Callable[[str], bytes],
    by_path: dict,
    cache: Path,
    w: Writer,
    fd: ModuleType,
    runtime: Path,
    built: dict[str, bytes] | None = None,
) -> None:
    folder = TREES[name]
    layout = json.loads(hydrate(f"{name}/layout.json"))
    layer_check(layout["entries"], by_path, name)
    home = w.out / ".home"
    kit = home / "derive" / name / "files"
    for e in layout["entries"]:
        if e.get("src") != "kit":
            continue
        rel = e["p"]
        data = (
            rewrite_receipt(hydrate(f"{name}/files/{rel}"), built or {}, spec)
            if rel == "receipt.json"
            else ours_bytes(spec, spec_dir, cache, rel, built)
        )
        e["h"], e["s"] = sha_bytes(data), len(data)
        w.put(folder, "files/" + rel, data)
        (kit / rel).parent.mkdir(parents=True, exist_ok=True)
        (kit / rel).write_bytes(data)
    if "receipt_sha256" in layout:
        layout["receipt_sha256"] = w.records[folder].get("files/receipt.json")
    w.put(folder, "layout.json", compact(layout))
    if name in NO_TREE:
        return
    fd.HOME = home
    if not fd.build_tree(name, layout, w.out / folder / "tree", runtime):
        raise Refused(f"{name}: its tree needs files from Xcode")


def derive(
    runtime: Path,
    out: Path,
    cache: Path,
    sdk: Path | None,
    native: Path | None,
    xct: str,
    jobs: int,
    spec_dir: Path = SPEC,
    row: dict | None = None,
    base_layer: Path | None = None,
    ours: Path | None = None,
    ours_not_release: bool = False,
) -> dict:
    out = check_out(out)
    runtime = runtime.resolve()
    if not runtime.is_dir():
        raise Refused(f"no runtime folder at {runtime}")
    spec = read_spec(spec_dir)
    if ours_not_release and ours is None:
        raise Refused("--ours-not-release needs --ours BUILT")
    if ours is None:
        raise Refused(
            "the derive spec pins our dylibs by sha256 and carries no copy: build them (canon/stack/kit/build_ours.py "
            "toolchain, fetch, build --sdk) and pass --ours DIR/out"
        )
    built, ours_record = read_ours_build(ours, spec, ours_not_release)
    tools = check_sdk(sdk, native, xct)
    for name, pkg in sorted(spec["packages"].items()):  # before the long runtime read
        if (
            not deb_path(cache, pkg).is_file()
            or sha(deb_path(cache, pkg)) != pkg["sha256"]
        ):
            raise Refused(
                f"the cache {cache} lacks the pinned package {name}: run derive_inputs.py fetch --cache {cache}"
            )
    row = row or descriptor_row()
    if spec["runtime_build"] != row["build"]:
        raise Refused(
            f"the derive spec is for runtime {spec['runtime_build']}, the tree's default runtime is {row['build']}"
        )
    base_layer = base_layer or REPO / "runtime/ui-runtime-inputs/base_layer.py"
    digest, inventory = check_runtime(runtime, row, jobs, base_layer)
    if len(inventory) != spec["inventory_rows"]:
        raise Refused(
            f"the runtime has {len(inventory)} inventory rows, the spec's tokens count {spec['inventory_rows']}"
        )
    hashes = [i.get("h") for i in inventory]
    by_path = {i["p"]: i["h"] for i in inventory if i["t"] == "f"}
    kv = load("kit_variant_di", HERE / "kit_variant.py")

    def hydrate(rel: str) -> bytes:
        return kv.hydrate((spec_dir / rel).read_bytes(), hashes)

    out.mkdir(parents=True, exist_ok=True)
    w = Writer(out)
    payload = "".join(
        json.dumps(i, sort_keys=True, separators=(",", ":")) + "\n" for i in inventory
    ).encode()
    w.put("runtime-base", "inventory.jsonl.xz", lzma.compress(payload, preset=1))
    fd = load("frostline_derive_di", STACK / "tools/frostline_derive.py")
    for name in TREES:
        derive_tree(name, spec, spec_dir, hydrate, by_path, cache, w, fd, runtime, built)
        say(stage="derive", tree=name, folder=TREES[name])
    combined = json.loads(hydrate("runtime/layout.json"))
    layer_check(combined["entries"], by_path, "runtime")
    w.put(COMBINED, "layout.json", hydrate("runtime/layout.json"))
    w.put(COMBINED, "receipt.template.json", hydrate("runtime/receipt.template.json"))
    for rel in ("receipt.json", "manifest.jsonl"):
        w.put(TRANSFER, rel, hydrate(f"runtime-transfer/{rel}"))
    if tools is not None:
        build_xct(w, tools)
    shutil.rmtree(out / ".home", ignore_errors=True)
    unequal = {
        rel
        for rel, want in spec.get("sealed", {}).items()
        if record_of(w, rel) not in (None, want)
    }
    # a built dylib that is not its pin: every place it went is named, whatever the spec seals
    not_pinned = [r for r, b in (built or {}).items() if sha_bytes(b) != spec["ours"][r]["sha256"]]
    for name, folder in TREES.items():
        files = w.records.get(folder, {})
        unequal.update(f"derive/{name}/files/{r}" for r in not_pinned if f"files/{r}" in files)
    unequal = sorted(unequal)
    common = {
        "runtime_build": row["build"],
        "runtime_version": row["version"],
        "fingerprint": digest,
        "ours": ours_record["source"],
    }
    for folder, files in sorted(w.records.items()):
        (out / folder / "derive.json").write_text(
            json.dumps(
                dict(common, folder=folder, files=files), indent=1, sort_keys=True
            )
            + "\n"
        )
    top = dict(
        common,
        format=FORMAT,
        spec_sha256=sha(spec_dir / "spec.json"),
        from_release=spec["from_release"],
        script_sha256=sha(Path(__file__)),
        xct=xct,
        folders=sorted(w.records),
        differs_from_release=unequal,
        ours=ours_record,
    )
    (out / "derive.json").write_text(json.dumps(top, indent=1, sort_keys=True) + "\n")
    say(
        stage="done", out=str(out), folders=len(w.records), differs_from_release=unequal, ours=ours_record["source"]
    )
    return top


def record_of(w: Writer, kit_rel: str) -> str | None:
    """The sha256 written for a kit path (derive/<name>/..., infra/runtime-transfer/...)."""
    parts = kit_rel.split("/")
    if parts[0] == "derive" and parts[1] == "runtime":
        return w.records.get(COMBINED, {}).get("/".join(parts[2:]))
    if parts[0] == "derive":
        return w.records.get(TREES.get(parts[1], ""), {}).get("/".join(parts[2:]))
    if parts[:2] == ["infra", "runtime-transfer"]:
        return w.records.get(TRANSFER, {}).get("/".join(parts[2:]))
    return None


def build_xct(w: Writer, tools: dict[str, str]) -> None:
    """stack/xct/libFrostlineXCTConfig2.dylib, built from the tree's source with the user's SDK and checked against helper.json."""
    with tempfile.TemporaryDirectory() as t:
        stack = Path(t) / "stack"
        shutil.copytree(STACK / "xct", stack / "xct")
        r = subprocess.run(
            ["bash", str(HERE / "build_xct_helper.sh"), str(stack)],
            env=dict(os.environ, **tools),
            capture_output=True,
            text=True,
        )
        if r.returncode != 0:
            raise Refused(
                "the XCTest helper build failed: "
                + (r.stderr or r.stdout).strip()[-600:]
            )
        name = json.loads((stack / "xct/helper.json").read_text())["dylib"]
        w.put("xct", name, (stack / "xct" / name).read_bytes())


# ---------------------------------------------------------------------------------------------------- spec (maintainers)


def make_spec(
    kit: Path, sealed: Path, out: Path, ours_table: dict, packages: dict, ours_build: Path
) -> dict:
    """The committed spec from a release: KIT its import-only kit (tokenised), SEALED the release's download kit (for the pins
    of the files that stay equal). Frostline's own files take their bytes from OURS_TABLE's sources, so a file of ours that
    changed in the tree (the capabilities record) changes its rows here, and every receipt that lists it. Each of our dylibs
    is re-pinned to the release's bytes, and only when OURS_BUILD (build_ours.py's out folder, built from the release's
    sources) built exactly those bytes: the pins follow the release, and a release whose dylibs its own sources do not
    build is refused."""
    tokens = json.loads((kit / "derive/TOKENS.json").read_text())
    out.mkdir(parents=True, exist_ok=True)
    files, sealed_pins = {}, {}
    ours_new = {rel: dict(src) for rel, src in ours_table.items()}
    built = read_built_for_spec(ours_build)

    def write(rel: str, data: bytes) -> None:
        (out / rel).parent.mkdir(parents=True, exist_ok=True)
        (out / rel).write_bytes(data)
        files[rel] = sha_bytes(data)

    for name in [*TREES, "runtime"]:
        src = kit / "derive" / name
        for p in sorted(src.rglob("*")):
            rel = str(p.relative_to(src))
            if not p.is_file() or (
                rel.startswith("files/") and rel != "files/receipt.json"
            ):
                continue
            write(f"{name}/{rel}", p.read_bytes())
    for rel in ("receipt.json", "manifest.jsonl"):
        write(
            f"runtime-transfer/{rel}",
            (kit / "infra/runtime-transfer" / rel).read_bytes(),
        )
    for rel, src in ours_new.items():
        if "build" in src:  # one of our dylibs: pinned to the release's bytes, which its own sources must build
            data = regular_bytes(sealed / "derive/additions/files" / rel)
            name = src["build"]
            if name not in built:
                raise Refused(f"--ours-build {ours_build}: the build has no {name}")
            if built[name] != sha_bytes(data):
                raise Refused(
                    f"the release ships {name} as {sha_bytes(data)[:12]}, but its sources build {built[name][:12]} "
                    f"(--ours-build {ours_build}): the pins follow only a release whose dylibs its own sources build"
                )
            src["sha256"] = sha_bytes(data)
        elif "spec" in src:  # a Frostline text file the release carries (the lavapipe ICD record)
            data = regular_bytes(sealed / "derive/additions/files" / rel)
            if binary(data):
                raise Refused(f"{rel} is a binary: the spec carries text only, so pin it as built ({{\"build\": NAME}})")
            write(src["spec"], data)
    changed = patch_ours(out, files, ours_new)
    for kit_rel, rec in tokens["files"].items():
        rel = kit_rel.replace("derive/", "", 1).replace(
            "infra/runtime-transfer/", "runtime-transfer/", 1
        )
        if rel not in changed:
            sealed_pins[kit_rel] = rec["sha256"]
    for name in TREES:
        p = sealed / "derive" / name / "files/receipt.json"
        if (
            p.is_file()
            and f"{name}/files/receipt.json" not in changed
            and f"derive/{name}/files/receipt.json" not in tokens["files"]
        ):
            sealed_pins[f"derive/{name}/files/receipt.json"] = sha(p)
    spec = {
        "format": SPEC_FORMAT,
        "from_release": json.loads((sealed / "stack/KIT-VERSION.json").read_text())[
            "release"
        ],
        "runtime_build": json.loads((kit / "stack/core.json").read_text())[
            "runtime_base"
        ]["runtime_build"],
        "inventory_rows": tokens["inventory_rows"],
        "files": files,
        "sealed": sealed_pins,
        "ours": ours_new,
        "packages": packages,
        "changed_from_release": sorted(changed),
    }
    (out / "spec.json").write_text(json.dumps(spec, indent=1, sort_keys=True) + "\n")
    return spec


def read_built_for_spec(folder: Path) -> dict[str, str]:
    """build_ours.py's out folder for the re-pin: each dylib's sha256, read from the file itself and equal to its record; a
    stamped build is refused."""
    try:
        record = json.loads(regular_bytes(folder / "build-ours.json"))
    except (Refused, ValueError) as e:
        raise Refused(f"--ours-build {folder}: no readable build-ours.json ({e})") from None
    if record.get("format") != OURS_BUILD_FORMAT or record.get("layer_stamp") is not False:
        raise Refused(f"--ours-build {folder}: not an unstamped {OURS_BUILD_FORMAT} build")
    out = {}
    for name, rec in sorted(record.get("outputs", {}).items()):
        data = regular_bytes(folder / name)
        if sha_bytes(data) != rec.get("sha256") or LAYER_STAMP_MARK in data:
            raise Refused(f"--ours-build {folder}: {name} is not the file build-ours.json records")
        out[name] = sha_bytes(data)
    return out


def patch_ours(out: Path, files: dict, ours: dict, built: dict[str, bytes] | None = None) -> set[str]:
    """Each receipt row of a Frostline file whose tree source changed, or that BUILT (by tree path) re-pins: its new sha256
    and size. Returns the spec files changed."""
    built = built or {}

    def size(rel: str, src: dict) -> int:
        return len(built[rel]) if rel in built else (REPO / src["tree"]).stat().st_size

    changed = set()
    for name in TREES:
        rp = out / name / "files/receipt.json"
        if not rp.is_file():
            continue
        receipt = json.loads(rp.read_text())
        hit = False
        for r in receipt.get("resources", []):
            rel = "resources/" + r["relative"]
            src = ours.get(rel)
            if src and ("tree" in src or rel in built) and r["sha256"] != src["sha256"]:
                if rel in built and r.get("origin"):
                    r["origin"] = r["origin"].replace(f"build {r['sha256'][:8]}", f"build {src['sha256'][:8]}")
                r["sha256"], r["size"] = src["sha256"], size(rel, src)
                if src.get("origin"):
                    r["origin"] = src["origin"]
                hit = True
        if hit:
            data = (json.dumps(receipt, indent=1, sort_keys=True) + "\n").encode()
            rp.write_bytes(data)
            files[f"{name}/files/receipt.json"] = sha_bytes(data)
            changed |= {f"{name}/files/receipt.json", f"{name}/layout.json"}
            lp = out / name / "layout.json"
            layout = json.loads(lp.read_text())
            for e in layout[
                "entries"
            ]:  # derive rewrites every Frostline row anyway; the spec carries no stale pin
                src = ours.get(e["p"]) if e.get("src") == "kit" else None
                if src and ("tree" in src or e["p"] in built):
                    e["h"], e["s"] = src["sha256"], size(e["p"], src)
            lp.write_bytes(compact(layout))
            files[f"{name}/layout.json"] = sha(lp)
    return changed


def repin(spec_dir: Path, ours_build: Path) -> list[str]:
    """Set the pins of our dylibs to OURS_BUILD's (build_ours.py's out folder, unstamped): the spec's `ours` pins (sha256
    only; the spec carries no dylib) and every receipt and layout row that lists them. The files the spec seals from the
    release that this changes are no longer sealed (changed_from_release names them). Returns the dylibs whose pins changed."""
    spec = read_spec(spec_dir)
    built_sha = read_built_for_spec(ours_build)
    dylibs = {rel: spec["ours"][rel] for rel in built_dylibs(spec)}
    names = {rel.rsplit("/", 1)[1]: rel for rel in dylibs}
    if set(names) != set(built_sha):
        raise Refused(
            f"--ours-build {ours_build}: built {', '.join(sorted(built_sha)) or 'nothing'}; the spec pins "
            f"{', '.join(sorted(names))}"
        )
    built: dict[str, bytes] = {}
    for name, rel in sorted(names.items()):
        data = regular_bytes(ours_build / name)
        if sha_bytes(data) != built_sha[name]:
            raise Refused(f"--ours-build {ours_build}: {name} changed while it was read")
        if built_sha[name] != dylibs[rel]["sha256"]:
            built[rel] = data
    for rel, data in built.items():
        spec["ours"][rel]["sha256"] = sha_bytes(data)
    changed = patch_ours(spec_dir, spec["files"], spec["ours"], built)
    for rel in changed:
        spec["sealed"].pop("derive/" + rel, None)
    spec["changed_from_release"] = sorted(set(spec["changed_from_release"]) | changed)
    (spec_dir / "spec.json").write_text(json.dumps(spec, indent=1, sort_keys=True) + "\n")
    out = sorted(rel.rsplit("/", 1)[1] for rel in built)
    say(stage="repin", spec=str(spec_dir), repinned=out)
    return out


# ---------------------------------------------------------------------------------------------------- main


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__.splitlines()[0],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser(
        "fetch",
        help="download the two pinned Ubuntu packages (Vulkan loader, Mesa lavapipe) into the cache",
    )
    f.add_argument("--cache", type=Path, required=True)
    d = sub.add_parser("derive", help="derive the inputs from your runtime (and SDK)")
    d.add_argument(
        "--runtime",
        type=Path,
        required=True,
        help="the RuntimeRoot of the runtime this kit is built for (canon/stack/runtimes)",
    )
    d.add_argument(
        "--out",
        type=Path,
        required=True,
        help="a new folder outside the repository (the inputs file's `derived`)",
    )
    d.add_argument(
        "--cache",
        type=Path,
        required=True,
        help="the inputs file's `cache` (after `fetch`)",
    )
    d.add_argument(
        "--sdk",
        type=Path,
        help="Xcode's iPhoneSimulator.sdk (the version the runtime descriptor names), for the XCTest helper",
    )
    d.add_argument(
        "--native-build",
        type=Path,
        help="folder with the pinned Swift 6.3.3 clang and cctools ld (build_xct_helper.sh)",
    )
    d.add_argument("--xct", choices=("build", "omit"), default="build")
    d.add_argument(
        "--ours",
        type=Path,
        help="build_ours.py's out folder: take our dylibs from that build (each must equal its pin)",
    )
    d.add_argument(
        "--ours-not-release",
        action="store_true",
        help="with --ours: accept built dylibs that differ from the pins; the kit's record says they are not the release's",
    )
    d.add_argument("--jobs", type=int, default=min(8, os.cpu_count() or 1))
    s = sub.add_parser(
        "spec",
        help="maintainers: write canon/stack/derive-spec from a release's import-only and sealed kits",
    )
    s.add_argument(
        "--kit",
        type=Path,
        required=True,
        help="the release's import-only kit, unpacked",
    )
    s.add_argument(
        "--sealed",
        type=Path,
        required=True,
        help="the release's sealed (download) kit, unpacked",
    )
    s.add_argument(
        "--ours-build",
        type=Path,
        required=True,
        help="build_ours.py's out folder from the release's sources (the train keeps it): our dylibs are re-pinned only "
        "when the release ships exactly what it built",
    )
    s.add_argument("--out", type=Path, default=SPEC)
    r = sub.add_parser("repin", help="set our dylibs' pins in the spec to an unstamped build_ours.py build's")
    r.add_argument("--ours-build", type=Path, required=True, help="build_ours.py's out folder (built without --layer-stamp)")
    r.add_argument("--spec", type=Path, default=SPEC)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "fetch":
            fetch(a.cache, read_spec(SPEC))
        elif a.cmd == "derive":
            derive(
                a.runtime, a.out, a.cache, a.sdk, a.native_build, a.xct, a.jobs,
                ours=a.ours, ours_not_release=a.ours_not_release,
            )
        elif a.cmd == "repin":
            repin(a.spec, a.ours_build)
        else:
            old = json.loads((a.out / "spec.json").read_text())
            make_spec(a.kit, a.sealed, a.out, old["ours"], old["packages"], a.ours_build)
    except Refused as e:
        print(f"derive_inputs: refused: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
