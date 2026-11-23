"""Device backend checks and their CLI registration."""

import argparse
import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, cast

import frostline_backend_origin as BO

Record = dict[str, Any]


@dataclass
class Probe:
    live_session: Callable[[], Record]
    send: Callable[..., Record]
    fail: type[Exception]
    device: str | None
    caller_uid: int | None

    def failure(self, kind: str, message: str, **extra: object) -> Exception:
        make = cast(Callable[..., Exception], self.fail)
        return make(kind, message, **extra)

    def project_backend(self) -> str | None:
        return (
            BO.project_backend(self.caller_uid) if self.caller_uid is not None else None
        )

    def configure_session(self, a: argparse.Namespace, s: Record) -> None:
        if declared := self.project_backend():
            s["probe_project_backend"] = declared
        if getattr(a, "project_origin", None) is not None:
            try:
                source, endpoint = self.parse_target(a.project_origin)
                s["project_origin"] = source + "|" + endpoint
            except self.fail:
                s["project_origin"] = ""

    def parse_target(self, setting: str | None) -> tuple[str, str]:
        source, sep, url = (setting or "").partition("|")
        if not sep or source not in (
            "launch-argument",
            "service-env-file",
            "dev-backend",
            "environment",
            "project",
        ):
            raise self.failure(
                "usage",
                "No configured backend URL was resolved.",
                next="Set backend_origin in .frostline/project.yaml or pass an observed URL.",
            )
        try:
            return source, BO.backend_endpoint(url)._replace(query="").geturl()
        except ValueError:
            raise self.failure(
                "usage",
                "The configured backend must be an HTTP(S) URL without credentials or spaces.",
            ) from None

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
            endpoint = BO.backend_endpoint(url)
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
        declared = s.get("probe_project_backend") or self.project_backend()
        if (not declared or BO.origin(declared) != target) and not BO.observed_origin(
            s.get("frames"), target
        ):
            raise self.failure(
                "usage",
                "Probes require a project backend_origin or an origin observed on this device.",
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

    def preflight(self, s: Record, timeout: float) -> Record:
        try:
            source, target = self.parse_target(
                s.get("project_origin")
                or "project|" + s.get("probe_project_backend", "")
            )
            if timeout < 10:
                return {
                    "ok": False,
                    "state": "pending",
                    "message": "Launch has little time left for a device request.",
                    "next": "frostline net probe --app-origin",
                }
            return self.request(s, target, source, timeout=min(12, timeout))
        except self.fail as error:
            return {
                "ok": False,
                "error": getattr(error, "kind", "tool-failed"),
                "message": str(error),
                **getattr(error, "extra", {}),
            }

    def run(self, a: argparse.Namespace) -> Record:
        if a.app_origin == (a.url is not None):
            raise self.failure("usage", "Choose one URL or --app-origin.")
        s = self.live_session()
        if a.app_origin:
            declared = s.get("probe_project_backend") or self.project_backend()
            source, url = self.parse_target(
                s.get("project_origin")
                or a.project_origin
                or "project|" + (declared or "")
            )
        else:
            source, url = "explicit", a.url
        return self.request(s, url, source, method=a.method, contains=a.contains)


def add_parser(sub: argparse._SubParsersAction, ex: Callable[..., Record]) -> None:
    net = sub.add_parser(
        "net",
        help="inspect the running device's HTTP(S) connection",
        **ex(
            "frostline net probe --app-origin",
            "frostline net probe 'https://api.example.test/health' --method HEAD",
        ),
    )
    probe = net.add_subparsers(dest="action", required=True).add_parser(
        "probe", help="make a read-only HTTP(S) request inside the app"
    )
    probe.add_argument("url", nargs="?")
    probe.add_argument(
        "--app-origin",
        action="store_true",
        help="use the configured backend of this launch",
    )
    probe.add_argument("--method", choices=("GET", "HEAD"), default="GET")
    probe.add_argument(
        "--contains",
        help="look for this UTF-8 text in the first 64 KiB of a GET response",
    )
    probe.add_argument("--project-origin", help=argparse.SUPPRESS)
