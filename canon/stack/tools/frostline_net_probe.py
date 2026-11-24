"""Device backend checks and their CLI registration."""

import argparse
import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, cast

import frostline_backend_origin as BO
from frostline_backend_origin import backend_endpoint as backend_endpoint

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
            target = BO.origin(url)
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
        kind = BO.address_class(endpoint.hostname or "")
        if kind == "blocked":
            raise self.failure(
                "usage", "Cloud metadata and special-use addresses are blocked."
            )
        admin_exception = target in BO.admin_origins()
        if kind == "restricted" and not admin_exception:
            raise self.failure(
                "usage",
                "The box administrator must authorize probes to this restricted origin.",
            )
        if not BO.observed_origin(s.get("frames"), target):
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
