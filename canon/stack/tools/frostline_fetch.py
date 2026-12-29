#!/usr/bin/env python3
"""frostline setup's download route: Apple's iOS simulator runtime fetched anonymously, decrypted and unpacked on Linux.

Only the download kit carries this module (with frostline_stream.py, frostline_apfs.py, the pinned file manifests and the
APFS layouts). The import-only kit (canon/stack/kit/kit_variant.py) leaves all of them out: there the user brings the runtime
(frostline setup --import-from) and frostline_setup.py never imports this file.

  POST gdmf.apple.com/v2/assets (Apple root CA pinned) -> asset record (updates.cdn-apple.com URL, _Measurement-SHA256,
  ArchiveDecryptionKey)
  stream path (run_setup_stream): ranged HTTPS -> AEA decrypt in memory (frostline_stream) -> AppleArchive/PBZX -> the
     DMG member -> APFS extents (frostline_apfs, the pinned layout) -> files checked against the pinned manifest -> sealed
  file path (download_tree): resumable ranged download (.part, If-Range, SHA-256 == pinned == _Measurement) -> AEA decrypt
     (pinned ipsw `fw aea`, key in a 0600 config file deleted in finally; never argv, never logs) -> bounded-memory
     AppleArchive/PBZX stream to the DMG member -> 7-Zip's RuntimeRoot; frostline_setup.run_setup verifies and seals it.
  no manifest (no list of Apple's file hashes, so no layout): either path's DMG -> 7-Zip into a throwaway folder -> the
     runtime's fingerprint checked there -> renamed into place (unpack_by_fingerprint).
"""

from __future__ import annotations

import argparse
import base64
import concurrent.futures
import contextlib
import hashlib
import io
import json
import lzma
import os
import posixpath
import resource
import shutil
import ssl
import stat
import struct
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from pathlib import Path, PurePosixPath
from types import ModuleType
from typing import TYPE_CHECKING, Any, cast

from frostline_errors import Step
from frostline_setup import (  # shared machinery of every route
    HERE,
    LAB2_VERIFY,
    MACHO_KINDS,
    OWN_CACHE,
    SETUP_DATA,
    UA,
    VERSION,
    DiskSampler,
    SetupError,
    Work,
    _hb,
    _ht,
    _progress,
    atomic_write,
    base_layer_module,
    cache_lock,
    cache_root,
    discard_unpack,
    extract_limit,
    extract_root,
    extract_runtime_tools,
    fetch,
    fix_7z_absolute_links,
    force_rmtree,
    has_manifest,
    inside,
    inspect_import,
    lab2_verifier,
    layer_root_private,
    load_manifest_mtimes,
    load_tools_table,
    log,
    macho_kind,
    make_readable,
    manifest_later,
    need,
    own_cache_uuid,
    pinned_tool,
    publish,
    route_line,
    run_capped,
    runtime_tools,
    sanitize,
    seal,
    seal_fast,
    sealed,
    select,
    sha_file,
    start_lab2_check,
    structure_ok,
    sweep_unverified,
    system_version,
    tools,
    unpack_by_fingerprint,
)

if TYPE_CHECKING:
    from frostline_setup import Quiet
    from frostline_ui import UI, Stage

# rel -> (kind, size, sha256, symlink target, executable, mtime_ns): frostline_setup.load_manifest_mtimes
type ManifestRow = tuple[str, int | None, str | None, str | None, bool, int]

GDMF = "https://gdmf.apple.com/v2/assets"
GDMF_UNTRUSTED = "gdmf.apple.com's certificate does not chain to the pinned Apple root: a proxy that inspects TLS must let gdmf.apple.com through untouched, or take the runtime from a .dmg (frostline setup --import-from PATH.dmg)"


def download_tools(
    cache: Path, tools_dir: Path | str | None = None, fetch_missing: bool = True
) -> dict[str, Path]:
    """The download route's tools: frostline_setup.tools() (7-Zip) plus Apple's root CA (the trust anchor for gdmf)."""
    out = tools(cache, tools_dir, fetch_missing)
    out["apple_root_ca"] = apple_root(
        load_tools_table()["tools"]["apple_root_ca"], cache, fetch_missing
    )
    return out


def apple_root(root: dict[str, str], cache: Path, fetch_missing: bool = True) -> Path:
    """canon4.19 r1: Apple's root certificate (the trust anchor for gdmf.apple.com) is fetched from its public URL into the cache
    and checked against the sha256 pinned in tools.json. No kit, patch or repository carries the file any more (canon4.18 H10
    shipped it in stack/setup). A copy beside tools.json is still used when it matches the pin."""
    for c in (SETUP_DATA / root["file"], cache / "tools" / "apple-root" / root["file"]):
        if c.is_file() and sha_file(c) == root["sha256"]:
            return c
    if not fetch_missing:
        raise SetupError(
            "Apple root CA not in the cache (frostline setup --fetch-tools)"
        )
    d = cache / "tools" / "apple-root"
    d.mkdir(parents=True, exist_ok=True)
    log("fetching Apple root CA ({})".format(root["url"]))
    fetch(root["url"], d / root["file"], root["sha256"])
    return d / root["file"]


def apple_ctx(cer_path: Path | str) -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)  # the pinned Apple root alone
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_verify_locations(cadata=Path(cer_path).read_bytes())
    return ctx


def resolve(row: dict, ctx: ssl.SSLContext) -> tuple[dict, str, str]:
    """Anonymous Pallas query. Returns (sanitized asset record, url, key). The key lives only in the return value."""
    body = json.dumps(
        {
            "AssetAudience": row["asset_audience"],
            "AssetType": row["asset_type"],
            "ClientVersion": 2,
            "RequestedBuild": row["build"],
        }
    ).encode()
    req = urllib.request.Request(
        GDMF, data=body, headers={"Content-Type": "application/json", "User-Agent": UA}
    )
    last = None
    for attempt in range(5):
        try:
            with urllib.request.urlopen(req, context=ctx, timeout=45) as r:
                raw = r.read()
            break
        except (urllib.error.URLError, OSError) as e:
            if isinstance(getattr(e, "reason", e), ssl.SSLCertVerificationError):
                raise SetupError(GDMF_UNTRUSTED) from None  # the same chain every try
            last = e
            time.sleep(2**attempt)
    else:
        raise SetupError(f"gdmf.apple.com unreachable: {type(last).__name__}")
    parts = raw.split(b".")
    if len(parts) != 3:
        raise SetupError("unexpected Pallas response shape")
    data = json.loads(base64.urlsafe_b64decode(parts[1] + b"==="))
    want_arch = [row["arch"]]
    match = [
        a
        for a in data.get("Assets", [])
        if a.get("Build") == row["build"] and a.get("Architectures") == want_arch
    ]
    if len(match) != 1:
        raise SetupError(
            f"Pallas returned {len(match):d} records for {row['build']} {row['arch']}"
        )
    a = match[0]
    key = a.get("ArchiveDecryptionKey")
    if not key:
        raise SetupError("Pallas record carries no archive key")
    url = a["__BaseURL"] + a["__RelativePath"]
    if not url.startswith("https://updates.cdn-apple.com/"):
        raise SetupError("unexpected archive host")
    meas = a.get("_Measurement-SHA256")
    meas_hex = base64.b64decode(meas).hex() if meas else None
    if a.get("_DownloadSize") != row["archive_bytes"]:
        raise SetupError(
            f"Pallas size {a.get('_DownloadSize')} differs from pinned {row['archive_bytes']:d}"
        )
    if meas_hex != row["archive_sha256"]:
        raise SetupError(
            "Pallas _Measurement-SHA256 differs from the pinned archive sha256"
        )
    rec = sanitize(
        {
            k: a.get(k)
            for k in (
                "Build",
                "SimulatorVersion",
                "Architectures",
                "AssetFormat",
                "_DownloadSize",
                "_UnarchivedSize",
                "_Measurement-SHA256",
                "__RelativePath",
                "__BaseURL",
            )
        }
    )
    rec["measurement_sha256_hex"] = meas_hex
    return rec, url, key


def download(
    url_fn: Callable[[], str],
    dest: Path | str,
    row: dict,
    state: dict,
    save_state: Callable[[], object],
    max_attempts: int = 12,
) -> dict[str, object]:
    """Single-stream ranged download into dest.part with resume. SHA-256 is computed while streaming (the existing
    prefix is re-hashed on resume). url_fn() re-resolves an expired URL."""
    dest = Path(dest)
    part = dest.with_name(dest.name + ".part")
    total = row["archive_bytes"]
    if dest.exists():
        if (
            dest.stat().st_size == total
            and state.get("archive_sha256") == row["archive_sha256"]
        ):
            return {"resumed_from": total, "seconds": 0.0, "already_complete": True}
        dest.rename(part)
    h = hashlib.sha256()
    offset = part.stat().st_size if part.exists() else 0
    if offset > total:
        part.unlink()
        offset = 0
    if offset and state.get("validator") is None:
        log("partial archive without a stored validator: restarting")
        part.unlink()
        offset = 0
    if offset:
        log("resuming at %.2f GB: re-hashing the existing prefix" % (offset / 1e9))
        with open(part, "rb") as f:
            left = offset
            while left:
                b = f.read(min(1 << 22, left))
                if not b:
                    raise SetupError("partial archive shrank while hashing")
                h.update(b)
                left -= len(b)
    resumed_from = offset
    t0 = time.monotonic()
    url = url_fn()
    attempts = 0
    last_report = time.monotonic()
    while offset < total:
        attempts += 1
        if attempts > max_attempts:
            raise SetupError(f"download failed after {max_attempts:d} attempts")
        headers = {
            "User-Agent": UA,
            "Accept-Encoding": "identity",
            "Range": f"bytes={offset:d}-",
        }
        if offset and state.get("validator"):
            headers["If-Range"] = state["validator"]
        try:
            with urllib.request.urlopen(
                urllib.request.Request(url, headers=headers), timeout=60
            ) as r:
                cr = r.headers.get("Content-Range", "")
                validator = r.headers.get("ETag") or r.headers.get("Last-Modified")
                if r.status == 200:
                    if offset:
                        log(
                            "server ignored the range or the object changed: restarting from 0"
                        )
                    offset = 0
                    h = hashlib.sha256()
                    mode = "wb"
                    if (
                        r.headers.get("Content-Length")
                        and int(r.headers["Content-Length"]) != total
                    ):
                        raise SetupError(
                            f"content length {r.headers['Content-Length']} differs from pinned {total:d}"
                        )
                elif r.status == 206:
                    if not cr.startswith(f"bytes {offset:d}-") or not cr.endswith(
                        f"/{total:d}"
                    ):
                        raise SetupError(
                            f"unsafe Content-Range {cr!r} for offset {offset:d}"
                        )
                    mode = "ab"
                else:
                    raise SetupError(f"HTTP {r.status:d}")
                if validator and validator != state.get("validator"):
                    state["validator"] = validator
                    save_state()
                with open(part, mode) as f:
                    while True:
                        b = r.read(1 << 23)
                        if not b:
                            break
                        if offset + len(b) > total:
                            raise SetupError("server sent more than the pinned size")
                        f.write(b)
                        h.update(b)
                        offset += len(b)
                        if time.monotonic() - last_report > 15:
                            last_report = time.monotonic()
                            rate = (offset - resumed_from) / max(1e-6, last_report - t0)
                            log(
                                f"download {offset / 1e9:.2f} / {total / 1e9:.2f} GB ({rate / 1e6:.0f} MB/s)"
                            )
                    f.flush()
                    os.fsync(f.fileno())
        except urllib.error.HTTPError as e:
            if e.code in (403, 404, 410):
                log(f"HTTP {e.code:d}: re-resolving the asset URL")
                url = url_fn()
            elif e.code == 416:
                offset = part.stat().st_size
            time.sleep(min(30, 2**attempts))
        except (urllib.error.URLError, OSError, TimeoutError) as e:
            log(
                f"transfer interrupted at {offset / 1e9:.2f} GB ({type(e).__name__}): retrying"
            )
            offset = part.stat().st_size if part.exists() else 0
            # The in-memory hash may be ahead of the file after a partial write: re-hash the prefix.
            h = hashlib.sha256()
            with open(part, "rb") as f:
                left = offset
                while left:
                    b = f.read(min(1 << 22, left))
                    h.update(b)
                    left -= len(b)
            time.sleep(min(30, 2**attempts))
    if part.stat().st_size != total:
        raise SetupError("archive length mismatch")
    digest = h.hexdigest()
    if digest != row["archive_sha256"]:
        part.unlink()
        raise SetupError(
            "archive sha256 {} differs from pinned/_Measurement {} (partial removed)".format(
                digest, row["archive_sha256"]
            )
        )
    os.replace(part, dest)
    state["archive_sha256"] = digest
    save_state()
    secs = time.monotonic() - t0
    return {
        "resumed_from": resumed_from,
        "seconds": secs,
        "bytes_transferred": total - resumed_from,
        "mb_per_s": (total - resumed_from) / max(1e-6, secs) / 1e6,
        "sha256": digest,
        "attempts": attempts,
    }


def decrypt(
    ipsw: Path,
    archive: Path,
    outdir: Path | str,
    key: str,
    work: Path | str,
    logpath: Path | str,
    jobs: int,
) -> tuple[Path, dict]:
    outdir = Path(outdir)
    if outdir.exists():
        shutil.rmtree(outdir)
    outdir.mkdir()
    priv = Path(tempfile.mkdtemp(prefix=".k-", dir=work))
    os.chmod(priv, 0o700)
    fd, cfg = tempfile.mkstemp(prefix="ipsw-", suffix=".json", dir=priv)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump({"fw": {"aea": {"key-val": key}}}, f)
        home = Path(work) / "home"
        tmpd = Path(work) / "tmp"
        home.mkdir(exist_ok=True)
        tmpd.mkdir(exist_ok=True)
        env = {
            "PATH": "/usr/bin:/bin",
            "HOME": str(home),
            "TMPDIR": str(tmpd),
            "GOMAXPROCS": str(jobs),
            "GOMEMLIMIT": "1GiB",
            "LANG": "C",
        }
        code, meta = run_capped(
            [
                str(ipsw),
                "--no-color",
                "--config",
                cfg,
                "fw",
                "aea",
                str(archive),
                "--output",
                str(outdir),
            ],
            logpath,
            env,
            secret=key,
        )
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(cfg)
        shutil.rmtree(priv, ignore_errors=True)
    meta["key_file_removed"] = not os.path.exists(cfg)
    if code != 0:
        raise SetupError(f"AEA decryption failed (exit {code:d}; log {logpath})")
    outs = [p for p in outdir.iterdir() if p.is_file()]
    if len(outs) != 1:
        raise SetupError(f"AEA decryption produced {len(outs):d} files")
    with open(outs[0], "rb") as f:
        if f.read(4) != b"AA01":
            raise SetupError("decrypted payload is not AA01")
    meta["bytes"] = outs[0].stat().st_size
    return outs[0], meta


AA_SIZES = {
    "1": 1,
    "2": 2,
    "4": 4,
    "8": 8,
    "A": 2,
    "B": 4,
    "C": 8,
    "S": 8,
    "T": 12,
    "F": 4,
}


def aa_fields(h: bytes) -> dict[str, Any]:
    out = {}
    i = 0
    while i < len(h):
        key = h[i : i + 3].decode("ascii")
        typ = chr(h[i + 3])
        i += 4
        if typ == "P":
            n = int.from_bytes(h[i : i + 2], "little")
            i += 2
        else:
            n = AA_SIZES.get(typ)
        if n is None or i + n > len(h):
            raise SetupError(f"unsupported or truncated AppleArchive field {key!r}")
        val = h[i : i + n]
        i += n
        out[key] = val.decode() if typ == "P" else int.from_bytes(val, "little")
    return out


def read_exact(r: io.BufferedIOBase | ChunkReader, n: int) -> bytes:
    b = r.read(n)
    if len(b) != n:
        raise SetupError("truncated AppleArchive")
    return b


def aa_header(r: io.BufferedIOBase | ChunkReader) -> dict[str, Any] | None:
    b = r.read(6)
    if not b:
        return None
    if len(b) != 6 or b[:4] != b"AA01":
        raise SetupError("expected AA01 header")
    return aa_fields(read_exact(r, int.from_bytes(b[4:], "little") - 6))


def pbzx_blocks(f: io.BufferedIOBase, n: int, jobs: int) -> Iterator[bytes]:
    """Yield decompressed PBZX blocks in order; at most 2*jobs blocks (<= 64 MiB each) in flight."""
    start = f.tell()
    if read_exact(f, 4) != b"pbzx":
        raise SetupError("expected pbzx stream")
    read_exact(f, 8)

    def dec(item: tuple[int, int, bytes]) -> bytes:
        size, packed, data = item
        out = data if size == packed else lzma.decompress(data)
        if len(out) != size:
            raise SetupError("invalid pbzx block size")
        return out

    with concurrent.futures.ThreadPoolExecutor(jobs) as pool:
        pending = []
        while f.tell() < start + n or pending:
            while f.tell() < start + n and len(pending) < 2 * jobs:
                size, packed = struct.unpack(">QQ", read_exact(f, 16))
                if max(size, packed) > 64 * 1024 * 1024:
                    raise SetupError("oversize pbzx block")
                pending.append(pool.submit(dec, (size, packed, read_exact(f, packed))))
            yield pending.pop(0).result()
    if f.tell() != start + n:
        raise SetupError("invalid pbzx framing")


class ChunkReader:
    def __init__(self, it: Iterable[bytes]) -> None:
        self.it = iter(it)
        self.buf = memoryview(b"")

    def read(self, n: int) -> bytes:
        out = bytearray()
        while len(out) < n:
            if not len(self.buf):
                try:
                    self.buf = memoryview(next(self.it))
                except StopIteration:
                    break
            take = min(n - len(out), len(self.buf))
            out += self.buf[:take]
            self.buf = self.buf[take:]
        return bytes(out)

    def drain(self) -> None:
        for _ in self.it:
            pass


def unpack_dmg(
    aa_path: Path | str, member: str, dest: Path | str, jobs: int
) -> dict[str, object]:
    """Stream the AA01 archive and write only the pinned DMG member (other members are read and discarded)."""
    t0 = time.monotonic()
    rows = []
    found = False
    with open(aa_path, "rb") as f:
        while (h := aa_header(f)) is not None:
            if h.get("YOP") != ord("E"):
                f.seek(h.get("DAT", 0), 1)
                continue
            r = ChunkReader(pbzx_blocks(f, h["DAT"], jobs))
            while (e := aa_header(r)) is not None:
                if e.get("TYP") != ord("F"):
                    raise SetupError("unexpected non-file AppleArchive entry")
                p = PurePosixPath(e["PAT"])
                if p.is_absolute() or ".." in p.parts:
                    raise SetupError("unsafe AppleArchive path")
                remaining = e.get("DAT", 0)
                rows.append({"path": str(p), "bytes": remaining})
                if str(p) == member:
                    found = True
                    tmp = Path(str(dest) + ".part")
                    with open(tmp, "wb") as out:
                        while remaining:
                            b = read_exact(r, min(1 << 22, remaining))
                            out.write(b)
                            remaining -= len(b)
                        out.flush()
                        os.fsync(out.fileno())
                    os.replace(tmp, dest)
                else:
                    while remaining:
                        remaining -= len(read_exact(r, min(1 << 22, remaining)))
                if e.get("YEC"):
                    read_exact(r, e["YEC"])
            r.drain()
    if not found:
        raise SetupError(f"DMG member {member} not in the archive")
    return {
        "seconds": time.monotonic() - t0,
        "members": rows,
        "self_maxrss_kb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
    }


class Fallback(Exception):
    """The stream path cannot run here: the caller runs the legacy file path (outside the cache lock)."""


def stream_available(
    cache: Path, tools_dir: Path | str | None, ui: UI | Quiet
) -> tuple[ModuleType | None, object]:
    sys.path.insert(0, str(HERE))
    import frostline_stream as FS

    if not FS.available():
        ui.detail(
            "stream path off: no usable libcrypto (AES-CTR, SHA-256) through ctypes"
        )
        return None, None
    lz = FS.lzfse_library(cache / "tools", log=ui.detail)
    if lz is None:
        return None, None
    return FS, lz


def apfs_layout(
    row: dict,
) -> tuple[Any, str | None]:  # ((frostline_apfs, Layout) or None, why not)
    """Read the pinned stream-APFS layout or return the reason to use a DMG."""
    rel = row.get("apfs_layout")
    if not rel:
        return None, "no layout for this build"
    path = SETUP_DATA / rel
    try:
        blob = path.read_bytes()
    except OSError:
        return None, f"layout file missing ({path.name})"
    pinned = row.get("apfs_layout_sha256")
    if hashlib.sha256(blob).hexdigest() != pinned:
        return None, "layout file differs from its pin"
    if not has_manifest(row):
        return (
            None,
            "no manifest in this kit (the layout route checks every file against it)",
        )
    sys.path.insert(0, str(HERE))
    try:
        import frostline_apfs as FA

        L = FA.Layout(blob)
        L.check_row(row)
        cast(Any, L).blob_bytes = len(blob)
    except Exception as e:  # noqa: BLE001 - any trouble: the DMG path
        return None, f"layout unusable ({e})"
    return (FA, L), None


def rate(row: dict, r: dict[str, Any]) -> str:
    """'<archive size> in <time> (<speed>/s)' of a download."""
    return f"{_hb(row['archive_bytes'])} in {_ht(r['seconds'])} ({_hb(r['bytes_transferred'] / max(r['seconds'], 1e-6))}/s)"


def heard(stg: Stage, text: str) -> None:
    """A line of the download for the log, and in the stage's own line that the connection is gone: its bar stood still for four minutes and said
    "4 s left" (MEASURED 2026-12-29). The next byte that comes takes the words away."""
    stg.note(text)
    if " retry " in text:
        stg.extra = "no answer from Apple, trying again"


def run_setup_stream(a: argparse.Namespace, ui: UI | Quiet) -> dict[str, Any]:
    """frostline setup: download -> verified tree -> sealed layer -> launch inputs, with progress on `ui`."""
    key, row = select(a)
    cache = cache_root(a.cache_dir)
    min_free = int(a.min_free_gb * 1e9)
    jobs = a.jobs or max(
        2,
        min(
            8,
            len(os.sched_getaffinity(0))
            if hasattr(os, "sched_getaffinity")
            else (os.cpu_count() or 2),
        ),
    )
    rt = cache / "runtimes"
    with cache_lock(cache):
        rt.mkdir(exist_ok=True)  # after cache_safe
        layer_root_private(rt)
        sweep_unverified(rt)  # a killed run's unchecked tree (unpack_by_fingerprint)
        FS, lz = stream_available(cache, a.tools_dir, ui)
        if FS is None:
            raise Fallback("stream path unavailable here")
        t_start = time.monotonic()
        sampler = DiskSampler(cache)
        work = Work(cache, key)
        st_ = work.state
        st_.setdefault("key", key)
        if st_.get("stage") not in (None, "stream", "stream-apfs", "extract", "seal"):
            st_.clear()  # a legacy run's state: the stream path starts over (the legacy intermediates are removed)
            for n in ("archive.aar", "archive.aar.part", "decrypted", "runtime.dmg"):
                p = work.dir / n
                if p.is_dir():
                    force_rmtree(p)
                elif p.exists():
                    p.unlink()
        st_.setdefault("stage", "stream")
        timings = {}
        prov: dict[str, Any] = {
            "kind": "frostline-setup",
            "setup_version": VERSION,
            "pipeline": "stream",
            "key": key,
            "build": row["build"],
            "version": row["version"],
            "arch": row["arch"],
            "platform": row["platform"],
            "source": "apple-mobileasset-anonymous",
            "started_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "host": os.uname().machine,
            "jobs": jobs,
        }
        staging = rt / (".staging-" + key)
        dmg = work.dir / "runtime.dmg"
        entry_stats = None
        shas = {}  # the fingerprint route's file hashes, reused by the seal
        tools_apfs = work.dir / "tools-apfs"
        if (
            st_.get("stage") == "stream-apfs"
        ):  # an interrupted stream-APFS run has no checkpoint: start over
            st_["stage"] = "stream"
            st_.pop("stream", None)
        apfs, apfs_why = (
            (None, "resuming a DMG download") if st_.get("stream") else apfs_layout(row)
        )
        prov["stream_apfs"] = {"used": False, "why_not": apfs_why}
        # canon4.37.8: the record says which unpack mode was asked for, by whom, and which one ran (4.37.7's install
        # gate could not tell the two kinds of install apart from the record)
        prov["unpack_mode"] = {
            "asked": "stream-apfs",
            "asked_by": "default",
            "ran": "dmg",
            "why_dmg": apfs_why,
        }
        try:
            tl = download_tools(cache, a.tools_dir)
            prov["tools"] = {
                n: {"path": str(p), "sha256": sha_file(p)} for n, p in tl.items()
            }
            prov["tools"]["lzfse_decoder"] = {
                "source": FS.LZFSE_SRC["url"],
                "source_sha256": FS.LZFSE_SRC["sha256"],
            }
            mwait = manifest_later(row) if has_manifest(row) else lambda **_: None
            # ---- 1a. canon4.26 goal 4: Apple -> verified RuntimeRoot in one pass (no DMG on disk); any layout
            # disagreement discards the tree and falls through to the DMG path below (a second download)
            if st_["stage"] == "stream" and apfs is not None:
                FA, layout = apfs
                if staging.exists():
                    with ui.stage("Clean up an interrupted unpack"):
                        force_rmtree(staging)
                if tools_apfs.exists():
                    force_rmtree(tools_apfs)
                need(cache, row["runtime_bytes"] * 1.05, min_free, "setup")
                staging.mkdir()
                (staging / "RuntimeRoot").mkdir(0o755)
                os.chmod(staging / "RuntimeRoot", 0o755)
                st_["stage"] = "stream-apfs"
                work.save()
                ctx = apple_ctx(tl["apple_root_ca"])
                abox = {}

                def a_url_fn() -> str:
                    rec, url, k = resolve(row, ctx)
                    abox["k"] = k
                    prov["asset"] = rec
                    return url

                def a_key_fn() -> bytes:
                    if "k" not in abox:
                        a_url_fn()
                    return base64.b64decode(abox.pop("k"))

                fell_back = None
                with ui.stage(
                    "Download and unpack from Apple", row["archive_bytes"], "bytes"
                ) as stg:
                    sink = FA.ApfsSink(
                        layout,
                        staging / "RuntimeRoot",
                        tools_apfs,
                        lambda: mwait(keep=True),
                        lzfse=lz,
                        jobs=jobs,
                        writers=min(4, jobs),
                        log=stg.note,
                    )
                    try:
                        r = FS.stream_to_dmg(
                            a_url_fn,
                            a_key_fn,
                            row,
                            str(dmg),
                            st_,
                            work.save,
                            jobs=jobs,
                            conns=a.connections,
                            progress=lambda d, t: stg.progress(d, t, ""),
                            log=lambda text: heard(stg, text),
                            lzfse=lz,
                            sink=sink,
                        )
                    except FA.LayoutError as e:
                        fell_back = str(e)
                        stg.warn(
                            f"the pinned layout does not match this download ({fell_back[:160]}); taking the DMG path"
                        )
                    except FS.Unsupported as e:
                        fell_back = str(e)
                        stg.warn(f"switching to the DMG path: {e}")
                    except FS.StreamError as e:
                        raise SetupError(str(e)) from e
                    finally:
                        abox.clear()
                    if fell_back is None:
                        rep = r.pop("apfs")
                        entry_stats = rep.pop("stats", None)
                        timings["stream"] = r
                        timings["extract"] = {
                            "seconds": r.get("apfs_finish_seconds", 0),
                            "overlapped_with_download": True,
                        }
                        prov["verification"] = rep
                        prov["stream_apfs"] = {
                            "used": True,
                            "layout_sha256": row["apfs_layout_sha256"],
                            "layout_bytes": getattr(layout, "blob_bytes", None),
                            "finish_seconds": r.get("apfs_finish_seconds"),
                        }
                        prov["unpack_mode"].update(ran="stream-apfs", why_dmg=None)
                        prov["route"] = route_line(
                            "downloaded", "unpacked by the pinned APFS layout", rep
                        )
                        stg.ok(
                            f"{rate(row, r)} · {rep['files_sha256_checked']:,} files, all match Apple's manifest"
                        )
                if fell_back is not None:
                    prov["stream_apfs"] = {"used": False, "fell_back": fell_back[:500]}
                    prov["unpack_mode"].update(
                        ran="dmg", why_dmg="fell back: " + fell_back[:300]
                    )
                    with ui.stage("Clean up the stream unpack"):
                        force_rmtree(staging)
                        if tools_apfs.exists():
                            force_rmtree(tools_apfs)
                    st_.clear()
                    st_.update(key=key, stage="stream")
                    work.save()
                else:
                    st_["stage"] = "seal"
                    st_["tools_apfs"] = str(tools_apfs)
                    work.save()
            # ---- 1. Apple -> DMG (one pass: download, AEA decrypt, AppleArchive/PBZX unpack)
            if st_["stage"] == "stream":
                have = (
                    dmg.with_name(dmg.name + ".part").stat().st_size
                    if dmg.with_name(dmg.name + ".part").exists()
                    else 0
                )
                try:  # SEC-3452: refused before the disk image's download, with the fix named
                    need(
                        cache,
                        row["dmg_bytes"] - have + row["runtime_bytes"] * 1.05,
                        min_free,
                        "setup",
                    )
                except SetupError as e:
                    raise SetupError(
                        f"{e}. The disk-image route needs that much: free more space or use a machine with a larger disk"
                    ) from None
                ctx = apple_ctx(tl["apple_root_ca"])
                box = {}

                def url_fn() -> str:
                    rec, url, k = resolve(row, ctx)
                    box["k"] = k
                    prov["asset"] = rec
                    return url

                def key_fn() -> bytes:
                    if "k" not in box:
                        url_fn()
                    return base64.b64decode(box.pop("k"))

                resumed = st_.get("stream", {}).get("cipher", 0)
                work.save()  # from here on there is something to go on with, or to take away: `setup --status` says so
                with ui.stage(
                    "Download from Apple", row["archive_bytes"], "bytes"
                ) as stg:
                    stg.note(
                        "iOS {}, {} from Apple; the next step (unpack) is usually the longest".format(
                            row["version"], _hb(row["archive_bytes"])
                        )
                    )
                    if resumed:
                        stg.note("resuming at %.2f GB" % (resumed / 1e9))
                    try:
                        r = FS.stream_to_dmg(
                            url_fn,
                            key_fn,
                            row,
                            str(dmg),
                            st_,
                            work.save,
                            jobs=jobs,
                            conns=a.connections,
                            progress=lambda d, t: stg.progress(d, t, ""),
                            log=lambda text: heard(stg, text),
                            lzfse=lz,
                        )
                    except FS.Unsupported as e:
                        stg.warn(f"switching to the file path: {e}")
                        box.clear()
                        work.state.clear()
                        work.save()
                        raise Fallback(str(e)) from e
                    except FS.StreamError as e:
                        raise SetupError(str(e)) from e
                    box.clear()
                    timings["stream"] = r
                    stg.ok(rate(row, r) + (", resumed" if r["resumed_from"] else ""))
                st_["stage"] = "extract"
                work.save()
            manifest = mwait()
            # ---- 2. DMG -> verified RuntimeRoot (in-flight verification against the manifest)
            if st_["stage"] == "extract":
                sys.path.insert(0, str(HERE))
                import frostline_extract as FX

                if staging.exists():
                    with ui.stage("Clean up an interrupted unpack"):
                        force_rmtree(staging)
                staging.mkdir(mode=0o700)
                need(cache, row["runtime_bytes"] * 1.02, min_free, "unpack")
                if (
                    manifest is None
                ):  # 7-Zip into a throwaway folder, the fingerprint there, then staging
                    with ui.stage("Unpack with 7-Zip and check the fingerprint") as stg:
                        rep, shas, timings["extract"] = unpack_by_fingerprint(
                            tl["7zip"],
                            dmg,
                            row,
                            work,
                            staging,
                            jobs,
                            a.base_layer_module,
                        )
                        prov["verification"] = rep
                        stg.ok(
                            f"{rep['files']:,} files · fingerprint {rep['inventory_sha256'][:12]} matches the pin"
                        )
                else:
                    with ui.stage(
                        "Unpack and check", row["runtime_bytes"], "bytes"
                    ) as stg:
                        stg.note(
                            "writing {:,} files and checking each against Apple's manifest: on most disks the slowest step".format(
                                sum(1 for v in manifest.values() if v[0] == "f")
                            )
                        )
                        rep = FX.extract(
                            tl["7zip"],
                            dmg,
                            row["volume_runtime_root"],
                            staging / "RuntimeRoot",
                            manifest,
                            jobs=min(4, jobs),
                            progress=lambda d, t, n: stg.progress(d, t, f"{n:,} files"),
                            log=stg.note,
                        )
                        entry_stats = rep.pop("stats", None)
                        prov["verification"] = rep
                        timings["extract"] = {"seconds": rep["seconds"]}
                        if not rep["ok"]:
                            atomic_write(
                                work.dir / "verification-failed.json",
                                json.dumps(rep, indent=1),
                            )
                            raise SetupError(mismatches(rep))
                        stg.ok(
                            f"{rep['files_sha256_checked']:,} files in {_ht(rep['seconds'])} · all match Apple's manifest"
                        )
                prov["created_empty_dirs"] = rep.get("created_empty_dirs", 0)
                prov["route"] = route_line("downloaded", "extracted with 7-Zip", rep)
                st_["stage"] = "seal"
                work.save()
            # ---- 3. seal + publish; lab 2's verify runs beside derive
            with ui.stage("Seal") as stg:
                t = time.monotonic()
                if (
                    manifest is None
                ):  # against the fingerprint: base_layer.make reuses the check's hashes (re-reads only on a resume)
                    digest, record, bl_src, bl_sha = seal(
                        staging, row, shas, jobs, a.base_layer_module, manifest=False
                    )
                    m, _ = base_layer_module(a.base_layer_module)
                else:
                    digest, record, m, bl_src, bl_sha = seal_fast(
                        staging, row, manifest, a.base_layer_module, stats=entry_stats
                    )
                if (
                    "route" not in prov
                ):  # a run resumed at the seal: its route from the state and the seal
                    prov["route"] = route_line(
                        "downloaded",
                        "unpacked by the pinned APFS layout"
                        if st_.get("tools_apfs")
                        else "extracted with 7-Zip",
                        {
                            "check": "fingerprint" if manifest is None else "manifest",
                            "inventory_sha256": record["inventory_sha256"],
                        },
                    )
                del manifest
                timings["seal"] = {"seconds": time.monotonic() - t}
                prov.update(sealed(digest, record, bl_src, bl_sha))
                stg.ok(f"receipt {digest[:12]}")
            prov["disk"] = sampler.stop()
            sampler = None
            prov["timings"] = timings
            prov["total_seconds"] = time.monotonic() - t_start
            prov["finished_utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            final = publish(cache, key, staging, prov)
            box2 = {}
            lab2_verify = lab2_verifier(m, bl_src, final, digest, box2)

            # lab 2's own check of the sealed layer, beside the runtime tools and the derive (canon4.15: before the prewarm;
            # MEASURED fresh VM, the two cold metadata walks side by side cost 62.6 s instead of 17.5 s). canon4.23: it now
            # leaves the launch's records behind, so the prewarm launch does not repeat it.
            LAB2_VERIFY.update(
                run=lab2_verify, box=box2, root=str(final / "RuntimeRoot")
            )
            # canon4.23: start it now, not after the runtime tools stage: it reads only the published layer; the tools stage
            # writes <layer>.tools beside it (not inside it: the custody identities and fast key stay as recorded)
            start_lab2_check()
            # canon4.12 (lab 4 L4-0066/0067): the runtime's shared-cache builder and order files, from the DMG before it goes,
            # verified against the pinned manifest and published next to the sealed layer (<layer>.tools, receipt bound to the
            # layer receipt). A failure is recorded and setup still succeeds: launches then run without a cache.
            with ui.stage("Runtime tools") as stg:
                try:
                    if row.get("own_cache"):
                        prov["runtime_tools"] = {"skipped": OWN_CACHE}
                        stg.ok(OWN_CACHE)
                    else:
                        if (
                            st_.get("tools_apfs") and not dmg.exists()
                        ):  # canon4.26: written by the stream-APFS install
                            extracted, tools_meta = (
                                Path(st_["tools_apfs"]),
                                {"pipeline": "stream-apfs"},
                            )
                        else:
                            extracted, tools_meta = extract_runtime_tools(
                                row, tl["7zip"], dmg, work.dir
                            )
                        prov["runtime_tools"] = runtime_tools(
                            row, extracted, tools_meta, final, digest
                        )
                        stg.ok("shared-cache builder and order files checked")
                except (SetupError, OSError, KeyError) as error:
                    prov["runtime_tools"] = {"error": str(error)}
                    stg.warn(
                        f"not available ({str(error)[:100]}); apps launch without the shared cache"
                    )
                atomic_write(
                    cache / "runtimes" / (key + ".setup.json"),
                    json.dumps(prov, indent=1, sort_keys=True) + "\n",
                )
            if dmg.exists() and not a.keep_archive:
                dmg.unlink()
            if not a.keep_work:
                force_rmtree(work.dir)
                with contextlib.suppress(OSError):
                    (cache / "work").rmdir()
            return prov
        finally:
            if sampler is not None:
                sampler.stop()


def download_tree(
    a: argparse.Namespace,
    row: dict,
    key: str,
    cache: Path,
    rt: Path,
    work: Work,
    st: dict,
    prov: dict,
    timings: dict,
    staging: Path,
    jobs: int,
    min_free: int,
) -> list | None:
    """run_setup's download route (the file path): Apple's anonymous MobileAsset -> AEA decrypt (ipsw) -> the DMG member
    -> 7-Zip's RuntimeRoot at staging/RuntimeRoot, resumable by stage (work.state). With no manifest the fingerprint is
    checked before the tree is moved into staging: returns [report, file hashes]; else None (run_setup checks staging)."""
    prov["source"] = "apple-mobileasset-anonymous"
    tl = download_tools(cache, a.tools_dir)
    prov["tools"] = {n: {"path": str(p), "sha256": sha_file(p)} for n, p in tl.items()}
    ctx = apple_ctx(tl["apple_root_ca"])
    archive = work.dir / "archive.aar"
    aa_dir = work.dir / "decrypted"
    dmg = work.dir / "runtime.dmg"
    key_box = {}

    def url_fn() -> str:
        rec, url, k = resolve(row, ctx)
        key_box["k"] = k
        prov["asset"] = rec
        return url

    if st.get("stage") in (None, "download", "decrypt"):
        ipsw = pinned_tool(
            "ipsw", load_tools_table()["tools"]["ipsw"], cache, a.tools_dir
        )
        prov["tools"]["ipsw"] = {"path": str(ipsw), "sha256": sha_file(ipsw)}
    if st.get("stage") in (None, "download"):
        st["stage"] = "download"
        _progress("download")
        work.save()
        have = (archive.stat().st_size if archive.exists() else 0) + (
            (work.dir / "archive.aar.part").stat().st_size
            if (work.dir / "archive.aar.part").exists()
            else 0
        )
        need(cache, row["archive_bytes"] - have, min_free, "download")
        timings["download"] = download(url_fn, archive, row, st, work.save)
        st["stage"] = "decrypt"
        _progress("decrypt")
        work.save()
    if st["stage"] == "decrypt":
        if "k" not in key_box:
            url_fn()
        need(cache, row["archive_bytes"], min_free, "decrypt")
        aa, meta = decrypt(
            ipsw,
            archive,
            aa_dir,
            key_box.pop("k"),
            work.dir,
            work.dir / "decrypt.log",
            min(4, jobs),
        )
        timings["decrypt"] = meta
        st["aa"] = str(aa)
        st["stage"] = "unpack"
        _progress("unpack")
        work.save()
        if not a.keep_archive:
            archive.unlink()
    key_box.clear()
    if st["stage"] == "unpack":
        need(cache, row["dmg_bytes"], min_free, "unpack")
        meta = unpack_dmg(st["aa"], row["dmg_member"], dmg, jobs)
        if dmg.stat().st_size != row["dmg_bytes"]:
            raise SetupError(
                f"DMG size {dmg.stat().st_size:d} differs from pinned {row['dmg_bytes']:d}"
            )
        timings["unpack"] = meta
        shutil.rmtree(aa_dir)
        st["stage"] = "extract"
        _progress("extract")
        work.save()
    checked = None
    if st["stage"] == "extract":
        need(cache, row["runtime_bytes"] * 1.1, min_free, "extract")
        if staging.exists():
            force_rmtree(staging)
        staging.mkdir(mode=0o700)
        try:
            if has_manifest(row):
                vol, meta = extract_root(
                    tl["7zip"],
                    dmg,
                    work.dir / "volume",
                    row["volume_runtime_root"],
                    work.dir / "extract.log",
                    limit=extract_limit(row),
                )
                os.rename(vol, staging / "RuntimeRoot")
                force_rmtree(work.dir / "volume")
            else:
                *checked, meta = unpack_by_fingerprint(
                    tl["7zip"], dmg, row, work, staging, jobs, a.base_layer_module
                )
        except (SetupError, OSError) as error:
            raise discard_unpack(
                rt / (key + ".extract-failed.log"), staging, work, error
            ) from error
        timings["extract"] = meta
        try:  # lab 4 L4-0066: the runtime tools, taken from the DMG before it goes (published after the seal)
            extracted, tools_meta = extract_runtime_tools(
                row, tl["7zip"], dmg, work.dir
            )
            st["tools_extracted"], st["tools_meta"] = str(extracted), tools_meta
        except (SetupError, OSError) as error:
            st["tools_error"] = str(error)
        if not a.keep_archive:
            dmg.unlink()
        st["stage"] = "verify"
        _progress("verify")
        work.save()
    return checked


def restore_links(
    root: Path, manifest: Mapping[str, Sequence[object]]
) -> list[dict[str, str | bool]]:
    """Create manifest symlinks that are absent on disk (7-Zip refuses links it deems dangerous)."""
    out = []
    for rel, r in sorted(manifest.items()):
        if r[0] != "l":
            continue
        p = inside(root, posixpath.dirname(rel)) / posixpath.basename(rel)
        if p.is_symlink() or p.exists():
            continue
        if not p.parent.is_dir():
            raise SetupError("cannot restore link (parent missing): " + rel)
        target = cast(str, r[3])  # a symlink row carries its target
        dest = posixpath.normpath(posixpath.join(posixpath.dirname(rel), target))
        contained = (
            not posixpath.isabs(target) and dest != ".." and not dest.startswith("../")
        )
        os.symlink(target, p)
        out.append({"path": rel, "target": target, "contained": contained})
    return out


def verify_tree(
    root: Path, manifest: dict[str, ManifestRow], row: dict, jobs: int
) -> tuple[dict[str, Any], dict[str, str]]:
    """Every entry against the pinned manifest; SystemVersion; Mach-O census. Returns (report, sha cache)."""
    t0 = time.monotonic()
    walked = {}
    for parent, dirs, files in os.walk(root, followlinks=False):
        for name in dirs + files:
            path = os.path.join(parent, name)
            walked[os.path.relpath(path, root)] = os.lstat(path)
    missing = sorted(set(manifest) - set(walked))
    extra = sorted(set(walked) - set(manifest))
    type_diff, size_diff, link_diff, exec_diff = [], [], [], []
    files = []
    counts = {"f": 0, "d": 0, "l": 0, "other": 0}
    for rel, s in walked.items():
        k = (
            "d"
            if stat.S_ISDIR(s.st_mode)
            else "l"
            if stat.S_ISLNK(s.st_mode)
            else "f"
            if stat.S_ISREG(s.st_mode)
            else "other"
        )
        counts[k] += 1
        r = manifest.get(rel)
        if r is None:
            continue
        if r[0] != k:
            type_diff.append(rel)
        elif k == "l":
            if os.readlink(os.path.join(root, rel)) != r[3]:
                link_diff.append(rel)
        elif k == "f":
            if s.st_size != r[1]:
                size_diff.append(rel)
            else:
                files.append(rel)
            if bool(s.st_mode & 0o100) != r[4]:
                exec_diff.append(rel)

    census = dict.fromkeys(MACHO_KINDS, 0)
    lock = threading.Lock()

    def one(rel: str) -> tuple[str, str]:
        h = hashlib.sha256()
        with os.fdopen(
            os.open(os.path.join(root, rel), os.O_RDONLY | os.O_NOFOLLOW), "rb"
        ) as f:
            head = f.read(1 << 20)
            h.update(head)
            while b := f.read(1 << 22):
                h.update(b)
        kind = macho_kind(head, row)
        with lock:
            census[kind] += 1
        return rel, h.hexdigest()

    shas = {}
    sha_diff = []
    with concurrent.futures.ThreadPoolExecutor(jobs) as pool:
        for rel, digest in pool.map(one, files, chunksize=64):
            shas[rel] = digest
            if digest != manifest[rel][2]:
                sha_diff.append(rel)
    sv, key_bins = system_version(root)
    report = {
        "seconds": time.monotonic() - t0,
        "entries": len(walked),
        "files": counts["f"],
        "directories": counts["d"],
        "symlinks": counts["l"],
        "other_types": counts["other"],
        "bytes": sum(walked[r].st_size for r in files),
        "manifest_entries": len(manifest),
        "missing": len(missing),
        "missing_sample": missing[:20],
        "extra": len(extra),
        "extra_sample": extra[:20],
        "type_mismatch": len(type_diff),
        "size_mismatch": len(size_diff),
        "sha256_mismatch": len(sha_diff),
        "symlink_target_mismatch": len(link_diff),
        "exec_bit_mismatch": len(exec_diff),
        "mismatch_sample": (type_diff + size_diff + sha_diff + link_diff)[:20],
        "files_sha256_checked": len(shas),
        "system_version": sv,
        "mach_o_census": census,
        "key_binaries": key_bins,
        "own_cache_uuid": own_cache_uuid(root, row),
    }
    report["failure"] = mismatches(report)
    report["ok"] = not any(report[k] for k in MISMATCHES) and structure_ok(report, row)
    return report, shas


MISMATCHES = (
    "missing",
    "extra",
    "type_mismatch",
    "size_mismatch",
    "sha256_mismatch",
    "symlink_target_mismatch",
)


def mismatches(report: dict[str, Any]) -> str:
    """A manifest check's failure: how many entries differ, by kind."""
    return "verification failed: " + json.dumps({k: report[k] for k in MISMATCHES})


def verify_download(
    root: Path,
    row: dict,
    work: Work,
    prov: dict,
    jobs: int,
    module_path: str | None = None,
) -> tuple[dict[str, Any], dict[str, str]]:
    """The download route's check of staging/RuntimeRoot: readable modes, 7-Zip's link text repaired, links 7-Zip refused and
    empty folders restored from the pinned manifest, then every entry against it (verify_tree). With no manifest (a resumed
    run: the tree was moved in after its fingerprint matched) the fingerprint is checked again."""
    if not has_manifest(row):
        return inspect_import(root, row, jobs, module_path)
    manifest = load_manifest_mtimes(row)
    make_readable(root)
    prov["absolute_symlinks_unprefixed"] = fix_7z_absolute_links(
        root, work.dir / "volume"
    )
    prov["restored_symlinks"] = restore_links(root, manifest)
    # Empty manifest directories absent from the tree carry no content: create them.
    empty = sorted(
        rel
        for rel, r in manifest.items()
        if r[0] == "d" and not os.path.lexists(root / rel)
    )
    for rel in empty:
        inside(root, rel).mkdir(parents=True, exist_ok=True)
    prov["created_empty_dirs"] = len(empty)
    return verify_tree(root, manifest, row, jobs)


HOSTS = (
    "gdmf.apple.com",
    "updates.cdn-apple.com",
)  # what the download route reaches (frostline doctor checks them)

ERRORS = (  # frostline_setup.explain: SetupError text -> (what, why, next step), the download route's own
    (
        "downloaded runtime's fingerprint check failed",
        "The unpacked download isn't the runtime this kit was tested with.",
        None,
        Step("setup", "--force"),
    ),
    (
        "gdmf.apple.com unreachable",
        "Couldn't reach Apple's asset server.",
        "Setup needs outbound HTTPS to gdmf.apple.com and updates.cdn-apple.com.",
        Step(
            "setup",
            hint="first see whether this machine reaches https://gdmf.apple.com",
        ),
    ),
    (
        "download failed",
        "The download from Apple kept failing.",
        "The connection to updates.cdn-apple.com dropped too often. Progress is kept.",
        Step("setup"),
    ),
)
