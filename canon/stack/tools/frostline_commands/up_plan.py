"""Deterministic launch decisions evaluated before their corresponding effects."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .up import UpArgs

DEFAULT_UP_TIMEOUT = 240.0
DEFAULT_UI_TIMEOUT = 300.0
EXEC_HOST_BOUND_S = 86400


class LaunchUsage(ValueError):
    """Invalid launch input and the fields returned by the CLI error envelope."""

    def __init__(self, message: str, **extra: object) -> None:
        super().__init__(message)
        self.extra = extra


@dataclass(frozen=True, slots=True)
class Readiness:
    seconds: float
    warning: str | None


def readiness(timeout: float | None, ui_timeout: float | None) -> Readiness:
    host = DEFAULT_UP_TIMEOUT if timeout is None else float(timeout)
    ui = DEFAULT_UI_TIMEOUT if ui_timeout is None else float(ui_timeout)
    seconds = max(host, ui)
    warning = None
    if ui_timeout is not None and ui > host:
        warning = (
            f"frostline: --ui-timeout {ui:.0f} s is longer than --timeout {host:.0f} s; "
            f"waiting up to {seconds:.0f} s for the first screen "
            "(pass --timeout to change the whole host budget)"
        )
    return Readiness(seconds, warning)


@dataclass(frozen=True, slots=True)
class LaunchTarget:
    target: str | None
    idle_seconds: int | None
    variant: str


def idle_seconds(text: str) -> int:
    match = re.fullmatch(r"\s*([0-9]+(?:\.[0-9]+)?)\s*([smh]?)\s*", str(text or ""))
    if not match:
        raise LaunchUsage("--idle wants a duration such as 30m, 2h or 900s")
    seconds = float(match[1]) * {"": 60, "s": 1, "m": 60, "h": 3600}[match[2]]
    if not 60 <= seconds <= EXEC_HOST_BOUND_S:
        raise LaunchUsage("--idle must be between 1m and 24h")
    return int(seconds)


# For what neither the caller nor the app's recipe says. The grammar has none of these: None is "not said".
UP_DEFAULTS = (("minutes", 23), ("variant", ""), ("time_scale", 1))


def apply_defaults(args: object) -> None:
    for name, value in UP_DEFAULTS:
        if getattr(args, name, None) is None:
            setattr(args, name, value)


def target_plan(args: UpArgs, target: str | None) -> LaunchTarget:
    idle = None
    if args.exec_host:
        idle = idle_seconds(args.idle or "30m")
        if not target and not args.app:
            target = "settings"
    elif args.idle:
        raise LaunchUsage("--idle goes with --exec-host")

    variant = args.variant or ""
    if args.auto_allow_alerts and "alert" not in variant:
        variant = "+".join(filter(None, (variant, "alertallow")))
    if args.instant_navigation and "instantnav" not in variant.split("+"):
        variant = "+".join(filter(None, (variant, "instantnav")))
    if args.location:
        match = re.fullmatch(
            r"\s*(-?[0-9]{1,2}(?:\.[0-9]{1,8})?)\s*,\s*(-?[0-9]{1,3}(?:\.[0-9]{1,8})?)\s*",
            args.location,
        )
        if not match or abs(float(match[1])) > 90 or abs(float(match[2])) > 180:
            raise LaunchUsage(
                "--location wants LAT,LON in degrees, e.g. 51.5072,-0.1276"
            )
        if "location." in variant:
            raise LaunchUsage(
                "give the location once (--location or a location. variant token)"
            )
        variant = "+".join(filter(None, (variant, f"location.{match[1]}_{match[2]}")))
    return LaunchTarget(target, idle, variant)


# what an answer about a device started with `up --instant-navigation` says under "navigation" (Go's status.InstantNavigation)
INSTANT_NAVIGATION = "instant: pushes, pops and zooms land at once (up --instant-navigation), which is not the motion a phone shows"


def navigation(variant: str | None) -> str | None:
    return INSTANT_NAVIGATION if "instantnav" in (variant or "").split("+") else None


def development_variant(variant: str) -> str:
    tokens = [token for token in variant.split("+") if token]
    if {"nodevice", "norelaunch"} & set(tokens):
        raise LaunchUsage(
            "--dev needs the device host; drop nodevice / norelaunch from --variant"
        )
    if "device" not in tokens and "services" not in tokens:
        tokens.append("device")
    return "+".join(tokens)


def clock_variant(variant: str, scale: int) -> tuple[str, int]:
    if scale == 1:
        return variant, scale
    if not 2 <= scale <= 1000:
        raise LaunchUsage(
            "--time-scale wants an integer N from 2 to 1000 (the device clocks run at 1/N)"
        )
    return "+".join(filter(None, (variant, f"timescale.{scale}"))), scale
