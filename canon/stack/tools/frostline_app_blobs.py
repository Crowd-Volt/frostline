"""Bounded, context-private content storage for simulator app files."""

import fcntl
import hashlib
import os
import re
import stat
import tarfile
import tempfile
import unicodedata
from collections import deque
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, BinaryIO

DIGEST = re.compile(r"[0-9a-f]{64}")
MAX_FILES = 20000
MAX_APP_BYTES = 2 << 30
CAPACITY = 4 << 30
CHUNK = 1 << 20
BLOB_OVERHEAD = 4096


def manifest_files(rows: object) -> dict[str, int]:
    """Validate a regular-file manifest and return its distinct blob sizes."""
    if not isinstance(rows, dict) or not rows or len(rows) > MAX_FILES:
        raise ValueError("invalid app manifest file count")
    blobs = {}
    prefixes: dict[str, str] = {}
    links: dict[str, str] = {}
    total = 0
    for path, entry in rows.items():
        if (
            not isinstance(path, str)
            or len(os.fsencode(path)) > 4096
            or "\\" in path
            or any(ord(c) < 32 or ord(c) == 127 for c in path)
        ):
            raise ValueError("invalid app manifest path")
        parts = path.split("/")
        if len(parts) > 47 or any(
            part in ("", ".", "..") or len(os.fsencode(part)) > 255 for part in parts
        ):
            raise ValueError("invalid app manifest path")
        for end in range(1, len(parts) + 1):
            prefix = "/".join(parts[:end])
            key = folded(prefix)
            if prefixes.setdefault(key, prefix) != prefix:
                raise ValueError("case-colliding app manifest paths")
            if end < len(parts) and prefix in rows and rows[prefix] != ["directory"]:
                raise ValueError("app manifest has a non-directory parent")
        if entry == ["directory"]:
            continue
        if isinstance(entry, list) and len(entry) == 2 and entry[0] == "symlink":
            target = entry[1]
            if (
                not isinstance(target, str)
                or not target
                or len(os.fsencode(target)) > 4096
                or target.startswith("/")
                or "\\" in target
            ):
                raise ValueError("invalid app manifest symlink")
            if any(ord(c) < 32 or ord(c) == 127 for c in target):
                raise ValueError("invalid app manifest symlink")
            links[folded(path)] = target
            continue
        if not isinstance(entry, list) or len(entry) != 3:
            raise ValueError("invalid app manifest entry")
        digest, size, mode = entry
        if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
            raise ValueError("invalid app file digest")
        if (
            type(size) is not int
            or size < 0
            or type(mode) is not int
            or mode not in (0o644, 0o755)
        ):
            raise ValueError("invalid app file size or mode")
        if blobs.setdefault(digest, size) != size:
            raise ValueError("inconsistent size for app file digest")
        total += size
        if total > MAX_APP_BYTES:
            raise ValueError("app manifest exceeds the app size limit")
    for path in links:
        validate_link(path, links)
    return blobs


def folded(path: str) -> str:
    return unicodedata.normalize("NFC", path).casefold()


def validate_link(path: str, links: dict[str, str]) -> None:
    pending = deque(path.split("/"))
    parts: list[str] = []
    hops = 0
    while pending:
        part = pending.popleft()
        if part in ("", "."):
            continue
        if part == "..":
            if not parts:
                raise ValueError("app manifest symlink leaves the bundle")
            parts.pop()
            continue
        target = links.get(folded("/".join([*parts, part])))
        if target is None:
            parts.append(part)
            continue
        hops += 1
        if hops > 40:
            raise ValueError("too many app manifest symlink hops")
        pending.extendleft(reversed(target.split("/")))


class BlobMiss(ValueError):
    """A cached file disappeared or no longer matches its digest."""


class HashReader:
    def __init__(self, source: BinaryIO) -> None:
        self.source = source
        self.checksum = hashlib.sha256()

    def read(self, length: int = -1, /) -> bytes:
        data = self.source.read(length)
        self.checksum.update(data)
        return data


class BlobStore:
    def __init__(self, root: Path, capacity: int = CAPACITY) -> None:
        self.root = root
        self.capacity = capacity

    @contextmanager
    def locked(self) -> Generator[None]:
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (self.root / ".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            for partial in self.root.glob(".partial-*"):
                partial.unlink()
            yield

    def missing(self, blobs: dict[str, int], *, touch: bool = False) -> list[str]:
        missing = []
        for digest, size in blobs.items():
            path = self.blob_path(digest)
            try:
                info = path.lstat()
            except FileNotFoundError:
                missing.append(digest)
                continue
            if not stat.S_ISREG(info.st_mode) or info.st_size != size:
                missing.append(digest)
            elif touch:
                os.utime(path, None, follow_symlinks=False)
        return missing

    def blob_path(self, digest: str) -> Path:
        if not DIGEST.fullmatch(digest):
            raise ValueError("invalid app file digest")
        return self.root / digest

    def _make_room(self, required: int, protected: set[str]) -> None:
        entries = []
        used = 0
        for path in self.root.iterdir():
            if DIGEST.fullmatch(path.name):
                info = path.lstat()
                cost = info.st_size + BLOB_OVERHEAD
                used += cost
                if path.name not in protected:
                    entries.append((info.st_mtime_ns, path, cost))
        if used + required - sum(cost for _, _, cost in entries) > self.capacity:
            raise ValueError("app exceeds the blob cache capacity")
        for _, path, cost in sorted(entries):
            if used + required <= self.capacity:
                break
            path.unlink()
            used -= cost

    def put(self, digest: str, size: int, source: BinaryIO) -> None:
        self.put_batch({digest: size}, [digest], source)

    def put_batch(
        self, blobs: dict[str, int], sent: list[str], source: BinaryIO
    ) -> None:
        """Verify the entire batch before evicting or publishing any files."""
        protected = set(blobs)
        if sum(size + BLOB_OVERHEAD for size in blobs.values()) > self.capacity:
            raise ValueError("app exceeds the blob cache capacity")
        partials: dict[str, Path] = {}
        try:
            for digest in sent:
                dest = self.blob_path(digest)
                size = blobs[digest]
                if size < 0:
                    raise ValueError("invalid app file size")
                with tempfile.NamedTemporaryFile(
                    dir=self.root, prefix=".partial-", delete=False
                ) as tmp:
                    partials[digest] = Path(tmp.name)
                    reader = HashReader(source)
                    remaining = size
                    while remaining:
                        block = reader.read(min(remaining, CHUNK))
                        if not block:
                            raise ValueError("app blob ended early")
                        tmp.write(block)
                        remaining -= len(block)
                    if reader.checksum.hexdigest() != digest:
                        raise ValueError("app blob hash mismatch")
                    os.fchmod(tmp.fileno(), 0o400)
                try:
                    old = dest.lstat()
                except FileNotFoundError:
                    continue
                if not stat.S_ISREG(old.st_mode) or old.st_size != size:
                    dest.unlink()
            needed = sum(
                blobs[key] + BLOB_OVERHEAD
                for key in partials
                if not (self.root / key).exists()
            )
            self._make_room(needed, protected)
            for digest, partial in partials.items():
                os.replace(partial, self.blob_path(digest))
        finally:
            for partial in partials.values():
                partial.unlink(missing_ok=True)

    @contextmanager
    def open(self, digest: str, size: int) -> Generator[BinaryIO]:
        blob = self.blob_path(digest)
        try:
            fd = os.open(blob, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError as error:
            if isinstance(error, FileNotFoundError) or blob.is_symlink():
                blob.unlink(missing_ok=True)
                raise BlobMiss("cached app file is missing") from error
            raise
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size != size:
                blob.unlink(missing_ok=True)
                raise BlobMiss("cached app file is invalid")
            yield stream


def write_archive(
    store: BlobStore, output: Path, name: str, rows: dict[str, list[Any]]
) -> None:
    """Copy blobs into an ordinary app archive while the cache is locked."""
    with output.open("xb") as stream:
        with tarfile.open(
            fileobj=stream, mode="w", format=tarfile.PAX_FORMAT
        ) as archive:
            links = []
            for path, row in sorted(rows.items()):
                entry = tarfile.TarInfo(f"{name}/{path}")
                if row == ["directory"]:
                    entry.type = tarfile.DIRTYPE
                    entry.mode = 0o755
                    archive.addfile(entry)
                elif row[0] == "symlink":
                    entry.type = tarfile.SYMTYPE
                    entry.linkname = row[1]
                    links.append(entry)
                else:
                    digest, entry.size, entry.mode = row
                    blob = store.blob_path(digest)
                    with store.open(digest, entry.size) as source:
                        reader = HashReader(source)
                        archive.addfile(entry, reader)
                        if reader.checksum.hexdigest() != digest:
                            blob.unlink(missing_ok=True)
                            raise BlobMiss("cached app file failed verification")
                    os.utime(blob, None, follow_symlinks=False)
            for entry in links:
                archive.addfile(entry)


MACHO_MAGICS = {
    bytes.fromhex(magic)
    for magic in (
        "feedface",
        "cefaedfe",
        "feedfacf",
        "cffaedfe",
        "cafebabe",
        "bebafeca",
        "cafebabf",
        "bfbafeca",
    )
}


def native_files(app: Path) -> dict[str, str]:
    """Fingerprint native executables and signing metadata for a resource-only update."""
    files = {}
    for path in app.rglob("*"):
        relative = path.relative_to(app)
        protected = any(
            part.casefold() == "_codesignature" for part in relative.parts
        ) or path.name.casefold() in {
            "info.plist",
            "embedded.mobileprovision",
        }
        if path.is_symlink():
            files[relative.as_posix()] = "link:" + os.readlink(path)
        elif path.is_dir():
            if protected:
                files[relative.as_posix()] = "directory"
        elif path.is_file():
            with path.open("rb") as source:
                prefix = source.read(4)
                if protected or prefix in MACHO_MAGICS:
                    checksum = hashlib.sha256(prefix)
                    while block := source.read(CHUNK):
                        checksum.update(block)
                    executable = path.stat().st_mode & 0o111
                    files[relative.as_posix()] = f"{executable}:{checksum.hexdigest()}"
    return files


def native_changed(old: Path, new: Path) -> bool:
    return not old.is_dir() or native_files(old) != native_files(new)
