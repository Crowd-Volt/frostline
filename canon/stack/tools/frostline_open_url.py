"""Deliver URLs to the selected app or its system browser."""

import argparse
import base64
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

import frostline_project as P

Record = dict[str, Any]


URL_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*$")


def link_scheme(url: str) -> str | None:
    scheme, sep, rest = url.partition(":")
    if (
        sep
        and rest
        and len(url.encode("utf-8")) <= 4096
        and URL_SCHEME.fullmatch(scheme)
        and all(c.isprintable() and not c.isspace() for c in url)
    ):
        return scheme.lower()
    return None


def web_url(url: str) -> bool:
    if link_scheme(url) not in {"http", "https"}:
        return False
    try:
        parsed = urlsplit(url)
        port = parsed.port
        return bool(parsed.hostname) and (port is None or port > 0)
    except ValueError:
        return False


def registered_url_schemes(s: Record) -> list[str]:
    import plistlib

    app = s.get("app") or {}
    if not app.get("dir") or not app.get("app_name"):
        return []
    try:
        with (Path(app["dir"]) / "expanded" / app["app_name"] / "Info.plist").open(
            "rb"
        ) as fp:
            entries = plistlib.load(fp).get("CFBundleURLTypes")
        arrays = [
            entry.get("CFBundleURLSchemes")
            for entry in entries
            if isinstance(entry, dict)
        ]
        return sorted(
            {
                scheme.lower()
                for schemes in arrays
                if isinstance(schemes, list)
                for scheme in schemes
                if isinstance(scheme, str) and URL_SCHEME.fullmatch(scheme)
            }
        )
    except (
        OSError,
        ValueError,
        TypeError,
        AttributeError,
        plistlib.InvalidFileException,
    ):
        return []


def url_routes(s: Record) -> dict[str, list[str]]:
    schemes = registered_url_schemes(s)
    return {
        "url_schemes": schemes,
        "fixture_routes": [
            url
            for url in s.get("fixture_routes", [])
            if len(url) <= P.FIXTURE_ROUTE_MAX and link_scheme(url) in schemes
        ],
    }


def deliver(
    s: Record, url: str, send: Callable[..., Record], error_type: type[Exception]
) -> str:
    fail = cast(Callable[..., Exception], error_type)
    scheme = link_scheme(url)
    if not scheme:
        raise fail(
            "usage",
            "Use a URL with a scheme and no literal whitespace (at most 4096 bytes).",
            delivered=False,
        )
    schemes = registered_url_schemes(s)
    if scheme not in schemes:
        raise fail(
            "usage",
            "The installed app does not register this URL scheme.",
            url_schemes=schemes,
            delivered=False,
        )
    try:
        result = send(s, "open-url", url, timeout=12, forget=True)
    except error_type as e:
        raise fail(
            getattr(e, "kind", "tool-failed"),
            str(e),
            **dict(getattr(e, "extra", {}), delivered=None),
        ) from None
    if result.get("status") != "ok" or result.get("delivered") is not True:
        refused = result.get("delivered") is False
        raise fail(
            "unsupported",
            "UIKit declined the URL."
            if refused
            else "The observer did not acknowledge the URL.",
            delivered=False if refused else None,
            url_schemes=schemes,
            next="Use a kit built with typed URL delivery."
            if not refused
            else "frostline status",
        )
    return scheme


def run(
    a: argparse.Namespace,
    live_session: Callable[[], Record],
    flow_frame: Callable[[Record], tuple[bytes | None, Record]],
    deliver_url: Callable[[Record, str], str],
    scene_orientation: Callable[[Record], int],
    interface_frame: Callable[[bytes, int], tuple[bytes, int, int]],
    png_bytes: Callable[..., bytes],
    app_alive: Callable[[Record], bool],
    app_gone: Callable[[Record], Exception],
    frame_wait: Callable[[Record], float],
) -> Record:
    s = live_session()
    wait_s = frame_wait(s)  # before delivery: a bad --wait opens nothing
    _, before = flow_frame(s)
    previous_count = before.get("count", 0)
    scheme = deliver_url(s, a.url)
    web = web_url(a.url)
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        raw, meta = flow_frame(s)
        count = meta.get("count", 0)
        if (
            raw is not None
            and meta.get("source") == before.get("source")
            # Reloading the same page can leave the acknowledged display unchanged.
            and (count > previous_count or (web and count == previous_count > 0))
        ):
            pixels, w, h = interface_frame(raw, scene_orientation(s))
            frame: Record = {
                "present_count": count,
                "present_ns": meta.get("present_ns"),
                "skipped": max(0, count - previous_count - 1),
                "w": w,
                "h": h,
            }
            if a.inline_png:
                png = png_bytes(pixels, w=w, h=h)
                if len(png) <= 512 * 1024:
                    frame["png_b64"] = base64.b64encode(png).decode("ascii")
                else:
                    frame["png_omitted"] = "size-limit"
            return {"ok": True, "delivered": True, "scheme": scheme, "frame": frame}
        if not before.get("source"):
            break
        time.sleep(0.01)
    # UIKit accepted the URL, so it opened. No new frame in time (a download first, an app busy loading) is not a failure,
    # but an app that died on the link is (REVIEW-1795 B1: the acknowledgement comes before the app handles the URL).
    if not app_alive(s):
        raise app_gone(s)
    return {
        "ok": True,
        "delivered": True,
        "scheme": scheme,
        "frame": None,
        "next": "frostline expect --visible LABEL   (opened; no new frame yet, so check the destination)",
    }


def add_parser(sub: argparse._SubParsersAction, ex: Callable[..., Record]) -> None:
    link = sub.add_parser(
        "open-url",
        help="open a URL on the selected device and capture a fresh presentation",
        **ex("frostline open-url 'myapp://fixture/list'"),
    )
    link.add_argument("url")
    link.add_argument(
        "--wait", metavar="S", help="wait up to S s (0.1-20; default 4) for a new frame"
    )
    link.add_argument(
        "--inline-png", action="store_true", help="include the PNG in the JSON result"
    )
