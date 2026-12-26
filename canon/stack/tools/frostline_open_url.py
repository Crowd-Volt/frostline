"""The URL helpers of the Python runtime: what an installed app registers, and the flow step that opens a URL. `frostline
open-url` itself is the Go core's."""

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import frostline_errors as ERR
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
            next=ERR.Step("status")
            if refused
            else ERR.Step(hint="use a kit built with typed URL delivery"),
        )
    return scheme
