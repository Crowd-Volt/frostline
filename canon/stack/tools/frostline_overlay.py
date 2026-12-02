"""Host admission and private snapshots for local developer launch artifacts."""

import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import struct
import tempfile
from collections.abc import Callable, Collection, Mapping
from contextlib import ExitStack
from pathlib import Path
from types import ModuleType
from typing import BinaryIO, TypedDict

CONFIG = Path("/etc/frostline/dev-overlay-uid")
SOURCE_ROOT = Path("/opt/frostline-dev-overlays")
STATE_CONFIG = Path("/etc/frostline/state")
SOURCE_OWNER = 0
EXPECTED_ENV = "FROSTLINE_DEV_OVERLAY_EXPECTED"
SNAPSHOT_DIR = "dev-overlay"
LEASE = "dev-overlay.lock"
RECEIPT = "dev-overlay.json"
MANIFEST = "manifest.json"
ABI = "arm64-ios-simulator"
ROLES = {
    "display_host": "DisplayHost",
    "ui_observer": "LinuxUIObserver.dylib",
    "indium_metal": "libFrostlineIndiumMetal.dylib",
    "uikit_mark": "LinuxUIKitMark.dylib",
    "sim_framebuffer": "FrostlineSimFramebuffer.dylib",
    "ax_lookup_cache": "LinuxAXLookupCache.dylib",
    "job_identity": "FrostlineJobIdentity.dylib",
    "network_state": "FrostlineNetState.dylib",
    "ax_systemwide": "FrostlineAXSystemWide",
    "daemon_diag": "LinuxDaemonDiag.dylib",
    "location_sim": "frostline-locationsim",
    "xpc_service_role": "FrostlineXPCServiceRole.dylib",
    "hosted_tree": "FrostlineHostedTree.dylib",
    "extension_registry_daemon": "LinuxExtRegistry.dylib",
    "webkit_bridge": "FrostlineWebKitBridge.dylib",
}
DIGEST = re.compile(r"[a-f0-9]{64}")
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
MAX_MANIFEST = 4096
MAX_ARTIFACT = 128 * 1024 * 1024
ROUTE_ENV = (
    "SUDO_USER",
    "SUDO_UID",
    "SSH_CONNECTION",
    "SSH_CLIENT",
    "SSH_TTY",
    "FROSTLINE_CALLER",
    "FROSTLINE_JOB_TOKEN",
    "FROSTLINE_REMOTE_REQUEST",
    "FROSTLINE_SERVE_CHILD",
    "FROSTLINE_SERVE_PIPE",
    "FROSTLINE_BACKGROUND_BUILD",
    "FROSTLINE_DYLD_CACHE_GENERATE",
)


class Manifest(TypedDict):
    schema: str
    abi: str
    kit_content_sha256: str
    artifacts: dict[str, str]


class Refused(ValueError):
    pass


def _team_host() -> bool:
    """a box whose devices several accounts share (the arbiter's registry exists)"""
    import frostline_config

    return frostline_config.team_box()


def _checked_dir(info: os.stat_result, owners: Collection[int]) -> None:
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid not in owners
        or info.st_mode & 0o022
    ):
        raise Refused("untrusted overlay directory or parent (owner or permissions)")


def _checked_file(info: os.stat_result, owner: int, name: str, maximum: int) -> None:
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != owner
        or info.st_nlink != 1
        or info.st_mode & 0o7022
        or not 0 < info.st_size <= maximum
    ):
        raise Refused(
            f"untrusted overlay file {name} (type, links, owner, permissions or size)"
        )


def _open(
    stack: ExitStack, path: str | Path, flags: int, dir_fd: int | None = None
) -> int:
    fd = os.open(path, flags, dir_fd=dir_fd)
    stack.callback(os.close, fd)
    return fd


def _directory_chain(
    stack: ExitStack, path: Path, owners: Collection[int]
) -> tuple[int, list[tuple[int, str, int]]]:
    if path.anchor != "/" or ".." in path.parts:
        raise Refused("overlay path must be absolute and contain no parent traversal")
    fd = _open(stack, "/", DIR_FLAGS)
    _checked_dir(os.fstat(fd), owners)
    chain = []
    for part in path.parts[1:]:
        parent = fd
        fd = _open(stack, part, DIR_FLAGS, parent)
        _checked_dir(os.fstat(fd), owners)
        chain.append((parent, part, fd))
    return fd, chain


def require_local(
    installed: bool, *, env: Mapping[str, str] | None = None, background: bool = False
) -> None:
    """Use host configuration and the real execution identity, even for a solo launch."""
    env = os.environ if env is None else env
    if _team_host():
        raise Refused("--dev-overlay is disabled on team hosts, including --solo")
    uid = os.getuid()
    if not installed or not uid or uid != os.geteuid():
        raise Refused(
            "--dev-overlay requires an installed kit running under the developer UID"
        )
    if (
        background
        or any(env.get(k) for k in ROUTE_ENV)
        or env.get("FROSTLINE_JOURNAL_VIA") == "mcp"
        or env.get("FROSTLINE_DEVICE") in ("bgcache", "bgls")
    ):
        raise Refused("--dev-overlay requires a direct local foreground up")
    try:
        with ExitStack() as stack:
            parent, _ = _directory_chain(stack, CONFIG.parent, {0})
            fd = _open(stack, CONFIG.name, FILE_FLAGS, parent)
            _checked_file(os.fstat(fd), 0, CONFIG.name, 32)
            enabled = os.read(fd, 33).strip() == str(uid).encode()
    except (OSError, Refused):
        enabled = False
    if not enabled:
        raise Refused(f"--dev-overlay requires root to configure {CONFIG} for this UID")


def source_path(raw: str | Path) -> Path:
    path = Path.cwd() / raw
    if not raw or ".." in path.parts or path.anchor != "/":
        raise Refused("overlay path must contain no parent traversal")
    return path


def _mount_id(fd: int) -> str:
    with open(f"/proc/self/fdinfo/{fd}", encoding="ascii") as info:
        return next(line.split()[1] for line in info if line.startswith("mnt_id:"))


def _source_directory(
    stack: ExitStack, path: Path
) -> tuple[int, list[tuple[int, str, int]]]:
    if ".." in path.parts:
        raise Refused("overlay path cannot contain parent traversal")
    if not path.is_relative_to(SOURCE_ROOT) or path == SOURCE_ROOT:
        raise Refused(f"overlay source must be below the root-owned {SOURCE_ROOT}")
    state_paths = [
        os.environ.get(key) for key in ("FROSTLINE_STATE", "ARM_RUNTIME_OUTPUT_ROOT")
    ]
    try:
        state_paths.append(STATE_CONFIG.read_text().strip())
    except FileNotFoundError:
        pass
    for state_path in state_paths:
        if not state_path:
            continue
        state = Path(state_path).resolve()
        if path.is_relative_to(state) or state.is_relative_to(path):
            raise Refused("overlay source overlaps launch state or guest outputs")
    root, anchor = _directory_chain(stack, SOURCE_ROOT, {0, SOURCE_OWNER})
    if os.fstat(root).st_uid != SOURCE_OWNER or _mount_id(root) != _mount_id(
        anchor[-1][0]
    ):
        raise Refused(
            "overlay source anchor must be root-owned and cannot be a mount alias"
        )
    fd, chain = _directory_chain(stack, path, {0, SOURCE_OWNER, os.getuid()})
    mount = _mount_id(root)
    if any(_mount_id(child) != mount for _, _, child in chain[len(anchor) - 1 :]):
        raise Refused("overlay sources cannot cross mounts")
    if os.fstat(fd).st_uid != os.getuid():
        raise Refused("overlay source directory must belong to the developer UID")
    return fd, chain


def requested(source: Path, kit_content: str) -> dict[str, str]:
    with ExitStack() as stack:
        directory, _ = _source_directory(stack, source)
        fd = _open(stack, MANIFEST, FILE_FLAGS, directory)
        _checked_file(os.fstat(fd), os.getuid(), MANIFEST, MAX_MANIFEST)
        return _manifest(os.read(fd, MAX_MANIFEST + 1), kit_content)["artifacts"]


def session_options(args: object) -> None:
    for option in (
        "standby",
        "warm",
        "clear_state",
        "from_device",
        "take_over_data",
        "dev",
        "force",
        "no_wait",
    ):
        if getattr(args, option, None):
            raise Refused(
                f"--dev-overlay cannot be combined with --{option.replace('_', '-')}"
            )


def worker_environment(expected: Mapping[str, str]) -> dict[str, str]:
    return {
        EXPECTED_ENV: json.dumps(expected, sort_keys=True),
    }


def verify_applied(expected: object, receipt: object) -> dict[str, str]:
    applied = receipt.get("applied") if isinstance(receipt, dict) else None
    if not isinstance(expected, dict) or not expected or applied != expected:
        raise Refused("requested overlay artifacts were not all applied")
    return dict(expected)


def write_applied(control: Path, receipt: Mapping[str, object]) -> None:
    verify_applied(receipt["artifacts"], receipt)
    with tempfile.NamedTemporaryFile(dir=control, mode="w", delete=False) as temp:
        json.dump(receipt, temp, sort_keys=True)
        os.fchmod(temp.fileno(), 0o400)
    Path(temp.name).replace(control / RECEIPT)


def read_applied(control_fd: int, expected: Mapping[str, str]) -> dict[str, str]:
    with ExitStack() as stack:
        fd = _open(stack, RECEIPT, FILE_FLAGS, control_fd)
        _checked_file(os.fstat(fd), os.getuid(), RECEIPT, MAX_MANIFEST)
        return verify_applied(expected, json.loads(os.read(fd, MAX_MANIFEST + 1)))


def require_controller_snapshot(controller: Path, snapshot: Path, state: Path) -> None:
    if (
        controller.parent != state / "controller-runs"
        or not controller.name.startswith("app-h85-I-")
        or snapshot != controller / SNAPSHOT_DIR / "snapshot"
    ):
        raise Refused("overlay snapshot is outside the verified launch controller")


def snapshot_lease(controller: Path) -> int:
    fd = os.open(controller / LEASE, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BaseException:
        os.close(fd)
        raise
    return fd


def clean_snapshot(controller: Path) -> None:
    if not (controller / SNAPSHOT_DIR).exists():
        return
    try:
        fd = snapshot_lease(controller)
    except (OSError, ValueError):
        return
    try:
        shutil.rmtree(controller / SNAPSHOT_DIR, ignore_errors=True)
    finally:
        os.close(fd)


def reap_stale_snapshots(controllers: Path) -> None:
    for controller in controllers.glob("app-h85-I-*"):
        if controller.is_dir() and not controller.is_symlink():
            clean_snapshot(controller)


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    out = {}
    for key, value in pairs:
        if key in out:
            raise Refused(f"duplicate overlay manifest key {key!r}")
        out[key] = value
    return out


def _manifest(data: bytes, kit_content: str) -> Manifest:
    try:
        doc = json.loads(data, object_pairs_hook=_unique_object)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as error:
        raise Refused("invalid overlay manifest JSON") from error
    if (
        not isinstance(doc, dict)
        or set(doc) != {"schema", "abi", "kit_content_sha256", "artifacts"}
        or doc["schema"] != "frostline-dev-overlay/1"
        or doc["abi"] != ABI
    ):
        raise Refused(f"overlay manifest must use frostline-dev-overlay/1 and {ABI}")
    if (
        not isinstance(kit_content, str)
        or not DIGEST.fullmatch(kit_content)
        or doc["kit_content_sha256"] != kit_content
    ):
        raise Refused("overlay manifest targets another kit build")
    artifacts = doc["artifacts"]
    if (
        not isinstance(artifacts, dict)
        or not artifacts
        or artifacts.keys() - ROLES.keys()
        or any(
            not isinstance(d, str) or not DIGEST.fullmatch(d)
            for d in artifacts.values()
        )
    ):
        raise Refused(
            "overlay manifest must list allowlisted artifact roles and their SHA-256 digests"
        )
    return doc


def _identity(info: os.stat_result) -> tuple[int, ...]:
    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_uid,
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def _read_digest(
    fd: int, size: int, name: str, write: Callable[[bytes], object] | None = None
) -> str:
    digest = hashlib.sha256()
    left = size
    while left:
        data = os.read(fd, min(left, 1 << 20))
        if not data:
            raise Refused(f"overlay source changed while staging {name}")
        digest.update(data)
        if write is not None:
            write(data)
        left -= len(data)
    if os.read(fd, 1):
        raise Refused(f"overlay source changed while staging {name}")
    return digest.hexdigest()


def _copy_artifact(
    fd: int, size: int, name: str, destination: Path, expected: str
) -> None:
    with destination.open("xb") as out:
        digest = _read_digest(fd, size, name, out.write)
        os.fchmod(out.fileno(), 0o400)
    if digest != expected:
        raise Refused(f"overlay digest mismatch for {name}")


def stage(source: Path, private_run: Path, kit_content: str) -> Path:
    """Copy a stable source directory into an atomically published, owner-only snapshot."""
    uid = os.getuid()
    root = private_run.lstat()
    if not stat.S_ISDIR(root.st_mode) or root.st_uid != uid or root.st_mode & 0o077:
        raise Refused("overlay snapshot requires a private run directory")
    snapshot = private_run / "snapshot"
    if os.path.lexists(snapshot):
        raise Refused("overlay snapshot already exists")
    staging = Path(tempfile.mkdtemp(prefix=".stage-", dir=private_run))
    try:
        with ExitStack() as stack:
            directory, chain = _source_directory(stack, source)
            initial = os.fstat(directory)
            if initial.st_uid != uid:
                raise Refused(
                    "overlay source directory must belong to the developer UID"
                )

            opened = {}

            def open_input(name: str, maximum: int) -> tuple[int, int]:
                fd = _open(stack, name, FILE_FLAGS, directory)
                before = os.fstat(fd)
                _checked_file(before, uid, name, maximum)
                opened[name] = (fd, before)
                return fd, before.st_size

            fd, size = open_input(MANIFEST, MAX_MANIFEST)
            data = os.read(fd, MAX_MANIFEST + 1)
            if len(data) != size:
                raise Refused("overlay source changed while reading manifest")
            doc = _manifest(data, kit_content)
            names = {ROLES[role] for role in doc["artifacts"]} | {MANIFEST}
            if set(os.listdir(directory)) != names:
                raise Refused(
                    "overlay directory contains extra files or is missing a listed artifact"
                )
            digests = {ROLES[role]: digest for role, digest in doc["artifacts"].items()}
            for name, digest in digests.items():
                fd, size = open_input(name, MAX_ARTIFACT)
                _copy_artifact(fd, size, name, staging / name, digest)
            digests[MANIFEST] = hashlib.sha256(data).hexdigest()
            for name, (fd, before) in opened.items():
                # Metadata alone can miss a same-size write on filesystems with coarse timestamps.
                os.lseek(fd, 0, os.SEEK_SET)
                checksum = _read_digest(fd, before.st_size, name)
                entry = os.stat(name, dir_fd=directory, follow_symlinks=False)
                identity = _identity(before)
                if (
                    checksum != digests[name]
                    or _identity(os.fstat(fd)) != identity
                    or _identity(entry) != identity
                ):
                    raise Refused(f"overlay source changed while staging {name}")
            if _identity(os.fstat(directory)) != _identity(initial):
                raise Refused("overlay source directory changed while staging")
            for parent, part, fd in chain:
                entry = os.stat(part, dir_fd=parent, follow_symlinks=False)
                _checked_dir(entry, {0, SOURCE_OWNER, uid})
                current = os.fstat(fd)
                if (entry.st_dev, entry.st_ino) != (current.st_dev, current.st_ino):
                    raise Refused("overlay directory path changed while staging")
        (staging / MANIFEST).write_bytes(data)
        (staging / MANIFEST).chmod(0o400)
        staging.rename(snapshot)
        return snapshot
    except OSError as error:
        raise Refused(f"cannot stage overlay: {error.strerror}") from error
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def read_snapshot(snapshot: Path, kit_content: str) -> Manifest:
    info = snapshot.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_mode & 0o077
        or info.st_uid != os.getuid()
    ):
        raise Refused("overlay snapshot is not private")
    with _snapshot_file(snapshot / MANIFEST, MAX_MANIFEST) as f:
        return _manifest(f.read(MAX_MANIFEST + 1), kit_content)


def validate_images(
    snapshot: Path, doc: Manifest, enabled: Mapping[str, bool], macho: ModuleType
) -> dict[str, Path]:
    """Verify the actual image type and simulator ABI before any native launch."""
    paths = {}
    for role, digest in doc["artifacts"].items():
        if not enabled[role]:
            raise Refused(f"overlay artifact {role} is disabled by the launch options")
        path = snapshot / ROLES[role]
        with _snapshot_file(path, MAX_ARTIFACT) as image_file:
            data = image_file.read(MAX_ARTIFACT + 1)
        if hashlib.sha256(data).hexdigest() != digest:
            raise Refused(f"overlay snapshot digest mismatch for {path.name}")
        try:
            image, _ = macho.arm64_image(data)
        except (macho.MachOError, ValueError, struct.error) as error:
            raise Refused(f"invalid overlay Mach-O image {path.name}") from error
        is_executable = not path.name.endswith(".dylib")
        if (
            image is None
            or image.cputype != macho.CPU_TYPE_ARM64
            or image.cpusubtype != 0
            or (image.build or {}).get("platform_id") != 7
            or image.filetype != (2 if is_executable else 6)
        ):
            raise Refused(
                f"overlay image {path.name} has an incompatible Mach-O ABI or type"
            )
        paths[role] = path
    return paths


def _snapshot_file(path: Path, maximum: int) -> BinaryIO:
    fd = os.open(path, FILE_FLAGS)
    f = os.fdopen(fd, "rb")
    try:
        info = os.fstat(fd)
        _checked_file(info, os.getuid(), path.name, maximum)
        if info.st_mode & 0o277:
            raise Refused(
                f"overlay snapshot file {path.name} must be private and read-only"
            )
    except BaseException:
        f.close()
        raise
    return f


def copy_to_prefix(source: Path, destination: Path, digest: str) -> str:
    """Publish a verified copy only at the runner's fixed, private destination."""
    with _snapshot_file(source, MAX_ARTIFACT) as inp:
        _copy_artifact(
            inp.fileno(),
            os.fstat(inp.fileno()).st_size,
            source.name,
            destination,
            digest,
        )
    destination.chmod(0o755)
    return digest


if __name__ == "__main__":
    import sys

    if len(sys.argv) != 3 or sys.argv[1] != "cleanup":
        raise SystemExit("usage: frostline_overlay.py cleanup CONTROLLER")
    clean_snapshot(Path(sys.argv[2]))
