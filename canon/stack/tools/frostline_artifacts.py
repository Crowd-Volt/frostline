"""Bounded storage and delivery for caller-owned code-mode artifacts."""

import argparse
import base64
import fcntl
import json
import os
import re
import stat
import tarfile
import tempfile
import uuid
from collections.abc import Callable, Generator, Sequence
from contextlib import ExitStack, contextmanager, suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO, cast

DIRECTORY = ".artifacts"
WORKSPACE = ".code"
PRIVATE_NAMES = {DIRECTORY, WORKSPACE}
MAX_RANGE = 64 << 10
MAX_ARTIFACT = 544 << 20
MAX_PER_CALLER = 2 << 30
MAX_COUNT = 2048
MAX_PAGE = 50
MAX_FILES = 40000
ID = re.compile(r"[0-9a-f]{32}")
KINDS = {"screenshot", "recording", "take", "snapshot", "report", "output"}
MANIFEST_URI = "frostline://artifacts"


class ArtifactError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class BoundedWriter:
    def __init__(self, dest: BinaryIO, limit: int) -> None:
        self.dest = dest
        self.limit = limit
        self.bytes = 0

    def write(self, data: bytes) -> int:
        self.bytes += len(data)
        if self.bytes > self.limit:
            raise ArtifactError("budget", "artifact exceeds the caller byte limit")
        return self.dest.write(data)


OPEN_DIR = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
OPEN_FILE = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK


@contextmanager
def open_path(root: Path | str, parts: Sequence[str], flags: int) -> Generator[int]:
    """Keep each lookup pinned inside root even if an intermediate name changes."""
    fd = os.open(root, OPEN_DIR)
    try:
        for name, mode in zip(
            parts, [OPEN_DIR] * (len(parts) - 1) + [flags], strict=True
        ):
            if name in ("", ".", "..") or "/" in name:
                raise ValueError("unsafe artifact component")
            successor = os.open(name, mode, dir_fd=fd)
            os.close(fd)
            fd = successor
        yield fd
    finally:
        os.close(fd)


def write_archive(source_fd: int, dest: BinaryIO, limit: int = MAX_ARTIFACT) -> int:
    """Archive the complete directory, bounded in bytes, depth and entry count."""
    writer = BoundedWriter(dest, limit)
    count = 0
    with tarfile.open(fileobj=cast(BinaryIO, writer), mode="w|") as archive:

        def walk(fd: int, parent: str, depth: int) -> None:
            nonlocal count
            if depth > 24:
                raise ArtifactError("budget", "artifact directory is too deep")
            with os.scandir(fd) as entries:
                for entry in entries:
                    count += 1
                    if count > MAX_FILES:
                        raise ArtifactError("budget", "artifact has too many entries")
                    with open_path_at(fd, entry.name) as child:
                        st = os.fstat(child)
                        name = parent + entry.name
                        if stat.S_ISDIR(st.st_mode):
                            info = tarfile.TarInfo(name)
                            info.type = tarfile.DIRTYPE
                            info.mode = 0o700
                            archive.addfile(info)
                            walk(child, name + "/", depth + 1)
                        elif stat.S_ISREG(st.st_mode):
                            if st.st_size > limit - writer.bytes:
                                raise ArtifactError(
                                    "budget", "artifact exceeds the caller byte limit"
                                )
                            info = tarfile.TarInfo(name)
                            info.size = st.st_size
                            info.mode = 0o600
                            with os.fdopen(os.dup(child), "rb") as content:
                                archive.addfile(info, content)
                        else:
                            raise ArtifactError(
                                "path", "artifact contains a special file"
                            )

        walk(source_fd, "", 0)
    return writer.bytes


@contextmanager
def open_path_at(fd: int, name: str) -> Generator[int]:
    try:
        child = os.open(name, OPEN_FILE, dir_fd=fd)
    except OSError as exc:
        raise ArtifactError(
            "path", "artifact contains an unreadable file or link"
        ) from exc
    try:
        yield child
    finally:
        os.close(child)


def archive_directory(path: Path, destination: Path, limit: int = MAX_ARTIFACT) -> int:
    """Used by the service to move an owned diagnostic snapshot across its output stage."""
    destination = Path(destination)
    with tempfile.TemporaryDirectory(
        prefix=".snapshot-", dir=destination.parent
    ) as scratch:
        staged = Path(scratch) / "snapshot.tar"
        with (
            open_path("/", Path(path).parts[1:], OPEN_DIR) as source_fd,
            staged.open("xb") as dest,
        ):
            size = write_archive(source_fd, dest, limit)
        os.link(staged, destination)
    return size


def catalog(root: Path, *, create: bool = False) -> Path:
    directory = root / "out" / DIRECTORY
    if directory.resolve() != directory:
        raise ArtifactError("path", "artifact output area cannot be a link")
    if create:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    return directory


def _handle(directory: Path, artifact_id: str) -> dict[str, Any]:
    if not isinstance(artifact_id, str) or not ID.fullmatch(artifact_id):
        raise ArtifactError("usage", "expected an artifact ID")
    try:
        with open_path(directory, [artifact_id, "handle.json"], OPEN_FILE) as fd:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise OSError("invalid catalog entry")
            item = json.loads(os.read(fd, 2049))
        if (
            not isinstance(item, dict)
            or set(item) != {"id", "kind", "bytes", "created", "run"}
            or item["id"] != artifact_id
            or item["kind"] not in KINDS
            or type(item["bytes"]) is not int
            or not 0 <= item["bytes"] <= MAX_ARTIFACT
            or not isinstance(item["created"], str)
            or not isinstance(item["run"], str)
        ):
            raise ValueError("invalid catalog entry")
        return item
    except (OSError, ValueError, TypeError) as exc:
        raise ArtifactError(
            "not-found", "no artifact with this ID in your output area"
        ) from exc


def _entries(directory: Path) -> list[dict[str, Any]]:
    if not directory.is_dir():
        return []
    ids = []
    with os.scandir(directory) as entries:
        for entry in entries:
            if ID.fullmatch(entry.name):
                ids.append(entry.name)
                if len(ids) > MAX_COUNT:
                    raise ArtifactError("budget", "artifact catalog is full")
    return [_handle(directory, artifact_id) for artifact_id in ids]


def publish(
    root: Path, source: Path, kind: str, run: str, *, limit: int = MAX_ARTIFACT
) -> dict[str, Any]:
    """Commit a handle only after its payload is complete."""
    source = Path(source)
    if (
        kind not in KINDS
        or not source.is_relative_to(root / "out" / WORKSPACE)
        or source == root / "out" / WORKSPACE
    ):
        raise ArtifactError("path", "artifact must be in the caller output area")
    directory = catalog(root, create=True)
    lock = os.open(directory / ".lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        entries = _entries(directory)
        headroom = MAX_PER_CALLER - sum(entry["bytes"] for entry in entries)
        if len(entries) >= MAX_COUNT or headroom <= 0:
            raise ArtifactError("budget", "artifact catalog is full")
        limit = min(limit, MAX_ARTIFACT, headroom)
        artifact_id = uuid.uuid4().hex
        with tempfile.TemporaryDirectory(prefix=".publish-", dir=directory) as scratch:
            stage = Path(scratch) / artifact_id
            stage.mkdir(mode=0o700)
            with (stage / "data").open("xb") as dest:
                with open_path(root, source.relative_to(root).parts, OPEN_FILE) as fd:
                    st = os.fstat(fd)
                    if stat.S_ISDIR(st.st_mode):
                        size = write_archive(fd, dest, limit)
                    elif stat.S_ISREG(st.st_mode):
                        if st.st_size > limit:
                            raise ArtifactError(
                                "budget", "artifact exceeds the caller byte limit"
                            )
                        writer = BoundedWriter(dest, limit)
                        while data := os.read(fd, 256 << 10):
                            writer.write(data)
                        if writer.bytes != st.st_size:
                            raise ArtifactError(
                                "changed", "output changed during publication"
                            )
                        size = writer.bytes
                    else:
                        raise ArtifactError(
                            "path", "artifact must be a regular file or directory"
                        )
            item = {
                "id": artifact_id,
                "kind": kind,
                "bytes": size,
                "created": datetime.now(timezone.utc).isoformat(),  # noqa: UP017 - the kit supports Python 3.10
                "run": run,
            }
            (stage / "handle.json").write_text(json.dumps(item), encoding="utf-8")
            stage.rename(directory / artifact_id)
        return item
    finally:
        os.close(lock)


def list_artifacts(
    root: Path, *, cursor: str | None = None, limit: int = 25
) -> dict[str, Any]:
    if (
        type(limit) is not int
        or not 1 <= limit <= MAX_PAGE
        or (
            cursor is not None
            and not (isinstance(cursor, str) and ID.fullmatch(cursor))
        )
    ):
        raise ArtifactError("usage", "list needs a valid cursor and limit from 1 to 50")
    items = sorted(
        _entries(catalog(root)),
        key=lambda row: (row["created"], row["id"]),
        reverse=True,
    )
    if cursor is not None:
        index = next((i for i, row in enumerate(items) if row["id"] == cursor), None)
        if index is None:
            raise ArtifactError(
                "not-found", "no artifact with this ID in your output area"
            )
        items = items[index + 1 :]
    return {
        "ok": True,
        "artifacts": items[:limit],
        "next": items[limit - 1]["id"] if len(items) > limit else None,
    }


def read_artifact(
    root: Path, artifact_id: str, *, offset: int = 0, length: int = MAX_RANGE
) -> dict[str, Any]:
    if (
        type(offset) is not int
        or offset < 0
        or type(length) is not int
        or not 1 <= length <= MAX_RANGE
    ):
        raise ArtifactError(
            "usage", "range needs a nonnegative offset and length from 1 to 65536"
        )
    directory = catalog(root)
    item = _handle(directory, artifact_id)
    if offset > item["bytes"]:
        raise ArtifactError("usage", "offset is past the end of this artifact")
    try:
        with open_path(directory, [artifact_id, "data"], OPEN_FILE) as fd:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_size != item["bytes"]:
                raise OSError("invalid artifact data")
            data = os.pread(fd, min(length, st.st_size - offset), offset)
    except OSError as exc:
        raise ArtifactError(
            "not-found", "no artifact with this ID in your output area"
        ) from exc
    end = offset + len(data)
    return {
        "ok": True,
        "artifact": item,
        "offset": offset,
        "bytes": len(data),
        "next": end if end < item["bytes"] else None,
        "data_b64": base64.b64encode(data).decode("ascii"),
    }


SAVE_CHUNK = 1 << 20


def _validate_save_name(name: str) -> None:
    if (
        not name
        or name in (".", "..")
        or "/" in name
        or "\0" in name
        or len(os.fsencode(name)) > 255
    ):
        raise ArtifactError("usage", "the destination needs a file name")


def save_artifact(
    root: Path, artifact_id: str, dir_fd: int, name: str
) -> dict[str, Any]:
    """dj-field B7: copy one whole artifact to NAME in DIR_FD as the caller (the installed client runs this as the member).

    The source is the caller's own catalog (another account's or token's handle is not found there); the payload must stay
    the size its handle records from open to end. The copy goes to a private temporary name first and is linked into
    place without replacing anything, so an existing file, a planted link or an interrupted copy never changes DEST;
    a retry after a failure starts again from nothing.
    """
    _validate_save_name(name)
    directory = catalog(root)
    item = _handle(directory, artifact_id)
    tmp = f".frostline.partial-{uuid.uuid4().hex}"
    created = False
    try:
        with ExitStack() as source:
            try:
                src = source.enter_context(
                    open_path(directory, [artifact_id, "data"], OPEN_FILE)
                )
                st = os.fstat(src)
            except OSError as exc:
                raise ArtifactError(
                    "not-found", "no artifact with this ID in your output area"
                ) from exc
            if not stat.S_ISREG(st.st_mode) or st.st_size != item["bytes"]:
                raise ArtifactError(
                    "not-found", "no artifact with this ID in your output area"
                )
            out = os.open(
                tmp,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                0o600,
                dir_fd=dir_fd,
            )
            created = True
            try:
                done = 0
                while done < item["bytes"]:
                    chunk = os.pread(src, min(SAVE_CHUNK, item["bytes"] - done), done)
                    if not chunk:
                        break
                    view = memoryview(chunk)
                    while view:
                        view = view[os.write(out, view) :]
                    done += len(chunk)
                if done != item["bytes"] or os.fstat(src).st_size != item["bytes"]:
                    raise ArtifactError(
                        "artifact",
                        "the artifact changed while it was copied; nothing was saved",
                    )
                os.fsync(out)
            finally:
                os.close(out)
        try:
            os.link(
                tmp, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd, follow_symlinks=False
            )
        except FileExistsError as exc:
            raise ArtifactError(
                "exists", f"{name} already exists; pick a new name"
            ) from exc
    finally:
        if created:
            with suppress(OSError):
                os.unlink(tmp, dir_fd=dir_fd)
    return {"ok": True, "artifact": item, "bytes": item["bytes"]}


def add_arguments(parser: argparse.ArgumentParser) -> argparse.ArgumentParser:
    sub = parser.add_subparsers(dest="action", required=True)
    listing = sub.add_parser(
        "list", help="list artifacts from this account across runs"
    )
    listing.add_argument("--cursor")
    listing.add_argument("--limit", type=int, default=25)
    reading = sub.add_parser("read", help="read one byte range as base64 JSON")
    reading.add_argument("id")
    reading.add_argument("--offset", type=int, default=0)
    reading.add_argument("--length", type=int, default=MAX_RANGE)
    saving = sub.add_parser("save", help="copy one whole artifact to a file of yours")
    saving.add_argument("id")
    saving.add_argument("dest", help="a new file; missing folders are made as you")
    return parser


def cli(
    root: Path,
    argv: list[str],
    parser: argparse.ArgumentParser | None = None,
    *,
    open_dir: Callable[[Path], Any] | None = None,
) -> dict[str, Any]:
    """OPEN_DIR(path) opens or creates a pinned directory as the caller for save."""
    parser = add_arguments(
        parser or argparse.ArgumentParser(prog="frostline artifacts")
    )
    args = parser.parse_args(argv)
    try:
        if args.action == "list":
            return list_artifacts(root, cursor=args.cursor, limit=args.limit)
        if args.action == "save":
            if open_dir is None:
                raise ArtifactError(
                    "usage", "save runs in the installed frostline command"
                )
            _validate_save_name(os.path.basename(args.dest))
            dest = Path(args.dest).expanduser().absolute()
            _handle(catalog(root), args.id)  # a missing handle makes no folder
            try:
                with open_dir(dest.parent) as fd:
                    return dict(
                        save_artifact(root, args.id, fd, dest.name), path=str(dest)
                    )
            except OSError as error:
                raise ArtifactError(
                    "path", f"could not save to {dest} ({error.strerror or error})"
                ) from error
        return read_artifact(root, args.id, offset=args.offset, length=args.length)
    except ArtifactError as error:
        return {"ok": False, "error": error.code, "message": str(error)}
    except OSError:
        return {
            "ok": False,
            "error": "artifact",
            "message": "could not access the artifact catalog",
        }


def add_parser(
    sub: argparse._SubParsersAction, ex: Callable[..., dict[str, Any]]
) -> None:
    add_arguments(
        sub.add_parser(
            "artifacts",
            help="list retained files or read one byte range as the caller",
            **ex(
                "frostline artifacts list",
                "frostline artifacts read 00000000000000000000000000000000 --length 4096",
                "frostline artifacts save 00000000000000000000000000000000 ~/takes/lane1/take.mp4",
            ),
        )
    )


def save_snapshot(
    snapshot: Path,
    destination: Path,
    stage_umask: Callable[[Path], None],
    fail: Callable[..., Exception],
) -> None:
    stage_umask(destination)
    destination.mkdir(parents=True, exist_ok=True)
    try:
        archive_directory(
            snapshot.parent.resolve() / snapshot.name,
            destination / "snapshot.tar",
            64 << 20,
        )
    except ArtifactError as error:
        raise fail(error.code, str(error)) from error
