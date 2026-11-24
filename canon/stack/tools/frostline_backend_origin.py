"""Origin authorization shared by device probes and backend pinning."""

import ipaddress
import json
import os
import re
import socket
import stat
from pathlib import Path
from urllib.parse import SplitResult, urlsplit

ADMIN_FILE = Path("/etc/frostline/probe-origins")
MAX_ADMIN_BYTES = 16 * 1024
OBSERVED_TAIL_BYTES = 256 * 1024
METADATA_HOSTS = frozenset(
    (
        "metadata",
        "metadata.google.internal",
        "metadata.goog",
        "instance-data",
        "instance-data.ec2.internal",
        "metadata.tencentyun.com",
        "metadata.platformequinix.com",
    )
)
METADATA_V4 = frozenset(
    ipaddress.IPv4Address(ip)
    for ip in (
        "169.254.169.254",
        "169.254.170.2",
        "169.254.170.23",
        "100.100.100.200",
        "168.63.129.16",
    )
)
METADATA_V6 = ipaddress.IPv6Network("fd00:ec2::/32")
NAT64 = ipaddress.IPv6Network("64:ff9b::/96")
HOST = re.compile(r"[a-z0-9._-]{1,253}", re.ASCII)


def _address(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        try:
            return ipaddress.IPv4Address(socket.inet_aton(host))
        except OSError:
            return None


def backend_endpoint(value: object) -> SplitResult:
    """Parse the permitted HTTP(S) syntax without retaining credentials or fragments."""
    if (
        not isinstance(value, str)
        or len(value.encode("utf-8")) > 300
        or "\\" in value
        or any(c.isspace() or not c.isprintable() for c in value)
    ):
        raise ValueError("invalid backend URL")
    parts = urlsplit(value)
    host = parts.hostname or ""
    port = parts.port
    if (
        parts.scheme not in ("http", "https")
        or parts.username is not None
        or parts.password is not None
        or port == 0
        or not host
        or (
            "[" in parts.netloc
            and (
                not isinstance(_address(host), ipaddress.IPv6Address)
                or not re.fullmatch(r"\[[^\[\]]+\](?::[0-9]+)?", parts.netloc)
            )
        )
        or (":" not in host and not HOST.fullmatch(host))
        or "%" in host
    ):
        raise ValueError("invalid backend URL")
    host = host.rstrip(".")
    if not host:
        raise ValueError("invalid backend host")
    if (ip := _address(host)) is not None:
        host = ip.compressed
    authority = f"[{host}]" if ":" in host else host
    if port and port != (443 if parts.scheme == "https" else 80):
        authority += f":{port}"
    return parts._replace(netloc=authority, fragment="")


def origin(value: object) -> str:
    """Return scheme, host and effective port as a canonical HTTP(S) origin."""
    parts = backend_endpoint(value)
    return f"{parts.scheme}://{parts.netloc}"


def project_backend(
    uid: int, *, start: str | os.PathLike[str] | None = None
) -> str | None:
    """Read the calling account's project from disk. CLI hints do not authorize a target."""
    import frostline_project as project

    root = project.find_root(start, uid=uid)
    if root is None:
        return None
    settings, _ = project.read_project_file(root, uid=uid)
    try:
        return (
            backend_endpoint(settings.get("backend_origin"))._replace(query="").geturl()
        )
    except ValueError:
        return None


def address_class(host: str) -> str:
    """Classify a literal. The observer enforces the same restriction after DNS."""
    if host in METADATA_HOSTS:
        return "blocked"
    if host == "localhost":
        return "restricted"
    ip = _address(host)
    if ip is None:
        return "public"
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        elif ip in NAT64:
            ip = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        elif ip in METADATA_V6 or 1 < int(ip) < 1 << 32:
            return "blocked"
    if (
        ip.is_unspecified
        or ip.is_multicast
        or (
            ip.version == 4
            and (ip in METADATA_V4 or ip.packed[0] == 0 or ip.packed[0] >= 240)
        )
    ):
        return "blocked"
    return (
        "public"
        if ip.is_global and not getattr(ip, "is_site_local", False)
        else "restricted"
    )


def admin_origins(path: str | os.PathLike[str] = ADMIN_FILE) -> frozenset[str]:
    """Read exact origin exceptions from a root-controlled directory and regular file."""
    path = Path(path)
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        folder = os.open(path.parent, flags | os.O_DIRECTORY)
        try:
            if (meta := os.fstat(folder)).st_uid != 0 or meta.st_mode & 0o022:
                return frozenset()
            fd = os.open(path.name, flags, dir_fd=folder)
            with os.fdopen(fd, "rb") as f:
                if (
                    (meta := os.fstat(f.fileno())).st_uid != 0
                    or meta.st_mode & 0o022
                    or not stat.S_ISREG(meta.st_mode)
                ):
                    return frozenset()
                raw = f.read(MAX_ADMIN_BYTES + 1)
        finally:
            os.close(folder)
        if len(raw) > MAX_ADMIN_BYTES:
            return frozenset()
        entries = set()
        for line in raw.decode("ascii").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = backend_endpoint(line)
            if parts.path not in ("", "/") or parts.query or "#" in line:
                return frozenset()
            entries.add(origin(line))
        return frozenset(entries)
    except (OSError, ValueError):
        return frozenset()


def observed_origin(frames: str | os.PathLike[str] | None, target: str) -> bool:
    """Accept only bounded origin events from this device session's observer log."""
    if not frames:
        return False
    for file in ("frostline-js-console.log", "frostline-js-console.log.1"):
        try:
            fd = os.open(
                Path(frames) / file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            )
            with os.fdopen(fd, "rb") as f:
                meta = os.fstat(f.fileno())
                if not stat.S_ISREG(meta.st_mode):
                    continue
                if meta.st_size > OBSERVED_TAIL_BYTES:
                    f.seek(meta.st_size - OBSERVED_TAIL_BYTES)
                    f.readline(OBSERVED_TAIL_BYTES)
                lines = f.read(OBSERVED_TAIL_BYTES).splitlines()
        except OSError:
            continue
        for line in reversed(lines):
            if len(line) > 1024 or b"http-origin" not in line:
                continue
            try:
                row = json.loads(line)
                if (
                    isinstance(row, dict)
                    and row.get("kind") == "http-origin"
                    and origin(row.get("origin")) == target
                ):
                    return True
            except ValueError:
                continue
    return False
