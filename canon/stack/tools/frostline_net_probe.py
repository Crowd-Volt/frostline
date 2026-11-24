"""Device backend checks, origin authorization, and CLI registration."""

import argparse
import ipaddress
import json
import os
import re
import socket
import stat
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast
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


Record = dict[str, Any]


@dataclass
class Probe:
    live_session: Callable[[], Record]
    send: Callable[..., Record]
    fail: type[Exception]
    device: str | None

    def failure(self, kind: str, message: str, **extra: object) -> Exception:
        make = cast(Callable[..., Exception], self.fail)
        return make(kind, message, **extra)

    def request(
        self,
        s: Record,
        url: str,
        source: str,
        method: str = "GET",
        contains: str | None = None,
        timeout: float = 12,
    ) -> Record:
        try:
            endpoint = backend_endpoint(url)
            target = origin(url)
        except ValueError:
            raise self.failure(
                "usage", "The probe needs an HTTP(S) URL without credentials or spaces."
            ) from None
        if contains is not None and (
            method != "GET" or not contains or len(contains.encode("utf-8")) > 256
        ):
            raise self.failure(
                "usage", "--contains needs a GET and 1 to 256 UTF-8 bytes."
            )
        kind = address_class(endpoint.hostname or "")
        if kind == "blocked":
            raise self.failure(
                "usage", "Cloud metadata and special-use addresses are blocked."
            )
        admin_exception = target in admin_origins()
        if kind == "restricted" and not admin_exception:
            raise self.failure(
                "usage",
                "The box administrator must authorize probes to this restricted origin.",
            )
        if not observed_origin(s.get("frames"), target):
            raise self.failure(
                "usage", "Probes require an origin observed on this device."
            )
        payload = {
            "url": endpoint.geturl(),
            "method": method,
            "contains": contains,
            "allow_restricted": admin_exception,
        }
        r = self.send(
            s,
            "net-probe-origin-v1",
            json.dumps(payload, ensure_ascii=False),
            timeout=timeout,
            forget=True,
        )
        if r.get("status") == "busy":
            raise self.failure("busy", "A probe is already running in this app.")
        if r.get("status") == "refused":
            raise self.failure(
                "usage",
                "The device refused an address for this target. The address may be restricted by the box administrator policy.",
            )
        if r.get("status") == "invalid":
            raise self.failure(
                "usage",
                "The device could not use this probe request.",
                next="Check the URL, --method and --contains.",
            )
        if r.get("status") != "done":
            raise self.failure(
                "unsupported",
                "The observer did not complete the device probe.",
                next="Use a kit with pinned device net probe support.",
            )
        http_ok = (
            isinstance(r.get("http_status"), int) and 200 <= r["http_status"] < 300
        )
        response_ok = (
            http_ok
            and (contains is None or r.get("matched") is True)
            and r.get("error_code") is None
        )
        return {
            "ok": response_ok,
            "device": self.device,
            "origin": target,
            "origin_source": source,
            "method": method,
            "trust": "device-default",
            **{
                key: r.get(key)
                for key in (
                    "dns",
                    "tcp",
                    "tls",
                    "http_status",
                    "body_bytes",
                    "truncated",
                    "error_domain",
                    "error_code",
                )
            },
            "response_check": {
                "ok": response_ok,
                "http_2xx": http_ok,
                "contains_matched": r.get("matched") if contains is not None else None,
            },
            **(
                {}
                if response_ok
                else {
                    "error": "tool-failed",
                    "message": "Device request or response check failed.",
                }
            ),
        }

    def run(self, a: argparse.Namespace) -> Record:
        return self.request(
            self.live_session(), a.url, "explicit", method=a.method, contains=a.contains
        )


def add_parser(sub: argparse._SubParsersAction, ex: Callable[..., Record]) -> None:
    net = sub.add_parser(
        "net",
        help="inspect the running device's HTTP(S) connection",
        **ex(
            "frostline net probe 'https://api.example.test/health' --method HEAD",
        ),
    )
    probe = net.add_subparsers(dest="action", required=True).add_parser(
        "probe", help="make a read-only HTTP(S) request inside the app"
    )
    probe.add_argument("url")
    probe.add_argument("--method", choices=("GET", "HEAD"), default="GET")
    probe.add_argument(
        "--contains",
        help="look for this UTF-8 text in the first 64 KiB of a GET response",
    )
