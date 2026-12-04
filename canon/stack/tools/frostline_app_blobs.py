"""Bounded, context-private content storage for simulator app files."""

import fcntl
import hashlib
import os
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import threading
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from pathlib import Path
from typing import Any, BinaryIO, cast

DIGEST = re.compile(r"[0-9a-f]{64}")
CAPACITY = 4 << 30
CHUNK = 1 << 20
BLOB_OVERHEAD = 4096


WireCodec = tuple[str, int] | tuple[()] | None
WireEntry = tuple[int, WireCodec]


DECODE_TIMEOUT_S = 30.0
WINDOW_LIMIT = 128 << 20
DecoderChild = Callable[..., AbstractContextManager[subprocess.Popen[bytes]]]


def validate_zstd_frame(frame: BinaryIO, wire_size: int, expected_size: int) -> None:
    """Check the framing from RFC 8878 before invoking a multi-format decoder."""
    if frame.read(4) != b"\x28\xb5\x2f\xfd":
        raise ValueError("app blob must be one standard Zstandard frame")

    def read_int(length: int) -> int:
        raw = frame.read(length)
        if len(raw) != length:
            raise ValueError("truncated Zstandard frame")
        return int.from_bytes(raw, "little")

    flags = read_int(1)
    if flags & 0x08:
        raise ValueError("reserved Zstandard frame bit")
    single = bool(flags & 0x20)
    window = 0
    if not single:
        descriptor = read_int(1)
        base = 1 << (10 + (descriptor >> 3))
        window = base + (base >> 3) * (descriptor & 7)
    read_int((0, 1, 2, 4)[flags & 3])
    field_size = (int(single), 2, 4, 8)[flags >> 6]
    if field_size:
        content = read_int(field_size) + (256 if field_size == 2 else 0)
        if single:
            window = content
        if content != expected_size:
            raise ValueError("Zstandard content size differs from app manifest")
    if window > WINDOW_LIMIT:
        raise ValueError("Zstandard window exceeds 128 MiB")
    while True:
        header = read_int(3)
        kind, size = (header >> 1) & 3, header >> 3
        if kind == 3 or size > min(window, 128 << 10):
            raise ValueError("invalid Zstandard block header")
        end = frame.tell() + (1 if kind == 1 else size)
        if end > wire_size:
            raise ValueError("truncated Zstandard block")
        frame.seek(end)
        if header & 1:
            break
    if frame.tell() + (4 if flags & 4 else 0) != wire_size:
        raise ValueError("Zstandard frame length differs from wire size")
    frame.seek(0)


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

    @contextmanager
    def decoded(
        self,
        source: BinaryIO,
        wire_size: int,
        codec: WireCodec,
        expected_size: int,
        spawn: DecoderChild,
    ) -> Generator[BinaryIO]:
        if codec is None:
            yield source
            return
        zstd = shutil.which("zstd")
        if zstd is None:
            raise ValueError("zstd is unavailable on the box")
        with tempfile.TemporaryFile(dir=self.root, buffering=0) as frame:
            remaining = wire_size
            while remaining:
                block = source.read(min(remaining, CHUNK))
                if not block:
                    raise ValueError("compressed app blob ended early")
                frame.write(block)
                remaining -= len(block)
            frame.seek(0)
            validate_zstd_frame(frame, wire_size, expected_size)
            with self.open(*codec) if codec else nullcontext() as base:
                cmd = [zstd, "-q", "-dc", "-M128MB", "--single-thread"]
                fds = ()
                if base is not None:
                    fds = (base.fileno(),)
                    cmd.append(f"--patch-from=/proc/self/fd/{fds[0]}")
                with spawn(
                    cmd,
                    stdin=frame,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    pass_fds=fds,
                ) as process:
                    assert process.stdout is not None
                    expired = threading.Event()

                    def expire() -> None:
                        expired.set()
                        process.kill()

                    deadline = threading.Timer(DECODE_TIMEOUT_S, expire)
                    deadline.start()
                    try:
                        try:
                            yield cast(BinaryIO, process.stdout)
                            if process.stdout.read(1) or process.wait():
                                raise ValueError(
                                    "invalid compressed app blob or expanded size"
                                )
                        finally:
                            deadline.cancel()
                            if process.poll() is None:
                                process.kill()
                            deadline.join()
                            if expired.is_set():
                                raise ValueError(
                                    "app blob decompression exceeded its deadline"
                                )
                    except ValueError:
                        if base is not None and codec:
                            base.seek(0)
                            reader = HashReader(base)
                            while reader.read(CHUNK):
                                pass
                            digest = reader.checksum.hexdigest()
                            if digest != codec[0]:
                                self.blob_path(codec[0]).unlink(missing_ok=True)
                                raise BlobMiss(
                                    "cached patch base hash mismatch"
                                ) from None
                        raise

    def put(self, digest: str, size: int, source: BinaryIO) -> None:
        self.put_batch({digest: size}, [digest], source)

    def put_batch(
        self,
        blobs: dict[str, int],
        sent: list[str],
        source: BinaryIO,
        *,
        wire: dict[str, WireEntry] | None = None,
        spawn: DecoderChild = subprocess.Popen,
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
                    with (
                        self.decoded(source, *wire[digest], size, spawn)
                        if wire
                        else nullcontext(source) as data
                    ):
                        reader = HashReader(data)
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
            if not stat.S_ISREG(info.st_mode):
                blob.unlink(missing_ok=True)
                raise BlobMiss("cached app file is invalid")
            if info.st_size != size:
                raise BlobMiss("cached app file size differs from the manifest")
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
