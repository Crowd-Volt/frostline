"""CLI declarations and effects for input."""

import argparse
import json
import math
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any

import frostline_cliux as CU

from .host import Host
from .schema import CodeMode, Command, Converter, Result, Route, Visibility, flag

KICK_PT, KICK_MS = 16.0, 100.0
CURVES = {"linear": "linear", "ease": "ease-in-out", "pan": "ease-out"}
SCROLL_MAX_PAGES = 100


@dataclass(frozen=True, slots=True)
class RotateArgs:
    orientation: str | None = flag(
        None,
        "orientation",
        help="portrait, landscape-left, landscape-right, upside-down, face-up, face-down, or 1..6",
    )
    wait: int | float | str = flag(
        3.0,
        "--wait",
        help="app seconds to wait for the interface to turn (default 3)",
        convert=Converter.DURATION,
    )


def rotate(a: RotateArgs | argparse.Namespace, host: Host) -> Result:
    """lab 2 C170: set the device orientation (the injector publishes it as backboardd does; the FrontBoard host turns the app's
    scene when the app supports it). Waits up to --wait seconds for the interface orientation to settle."""
    assert a.orientation is not None  # required positional
    name = a.orientation.lower()
    d = host.DEVICE_ORIENTATIONS.get(name) or (
        int(name) if name.isdigit() and 1 <= int(name) <= 6 else None
    )
    if d is None:
        raise host.Fail(
            "usage",
            "orientation must be one of {} or 1..6".format(
                ", ".join(host.DEVICE_ORIENTATIONS)
            ),
        )
    s = host.live_session()
    before = host.scene_orientation(s)
    n, r = host.send_plan(s, [host.step(host.STEP_DEVICE_ORIENTATION, arg=d)])
    expect = {1: 1, 2: 2, 3: 4, 4: 3}.get(d)
    ts = host.session_time_scale(s)
    after, deadline = (
        before,
        time.time() + (host.dur(a.wait, "--wait", "s", n=ts) if expect else 0.5) * ts,
    )  # face up/down keep the interface
    while True:
        after = host.scene_orientation(s)
        if after == expect or time.time() >= deadline:
            break
        time.sleep(0.05)
    if after != before:
        time.sleep(0.3)  # the first frame in the new orientation
    names = {v: k for k, v in host.DEVICE_ORIENTATIONS.items()}
    iface = {1: "portrait", 2: "upside-down", 3: "landscape-right", 4: "landscape-left"}
    return {
        "ok": r.get("status") == "done",
        "device": names[d],
        "interface": iface.get(after, after),
        "interface_before": iface.get(before, before),
        "followed": after == expect if expect else None,
        "plan": n,
        "injector": r.get("status"),
    }


ROTATE = Command(
    name="rotate",
    args_type=RotateArgs,
    handler=rotate,
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE, Route.CODE_MODE)),
    summary="turn the device; the app's interface follows if the app supports it (lab 2 C170)",
    examples=(
        "frostline rotate landscape-left",
        "frostline rotate portrait",
        "frostline rotate 4   (UIDeviceOrientation)",
    ),
    code_mode=CodeMode(
        (
            (
                (
                    "orientation",
                    '"portrait" | "upside-down" | "landscape-left" | "landscape-right" | "face-up" | "face-down"',
                ),
            ),
        ),
        "FrostlineResult & { interface?: string | number; followed?: boolean | null }",
        doc="Turn the selected device and check whether its app followed.",
    ),
    manifest_routes={
        "rotate": {
            "cli": ["rotate"],
            "scope": "drive",
            "pos": ["W"],
            "flags": {"--wait": "N"},
            "min_pos": 1,
        }
    },
    manifest_verbs={
        "rotate": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 60,
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/input.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": ["rotate", "free"],
            "skill": False,
            "not_in_skill": "See the CLI help for this command.",
            "cli_only": "Use code mode for typed device operations.",
        }
    },
)


@dataclass(frozen=True, slots=True)
class DoubleTapArgs:
    x: float | str | None = flag(None, "x", convert=Converter.COORD_OR_REF)
    y: float | None = flag(None, "y", nargs="?", convert=float)
    hold: int = flag(40, "--hold", convert=int)
    gap: int = flag(90, "--gap", convert=int)


def double_tap(a: DoubleTapArgs | argparse.Namespace, host: Host) -> Result:
    """lab 2 P111: two taps in one injector plan (down hold, up, gap, down hold, up), so UIKit sees a double tap."""
    s = host.live_session()
    sz = host.screen_size(s)
    o = host.scene_orientation(s)  # lab 2 C119
    iw, ih = host.interface_size(o, size=sz)
    px, py, target = host.action_point(s, a, "double-tap")
    host.point_check(iw, ih, (px, py))
    x, y = host.to_display(o, px, py, size=sz)
    plan = [
        host.step(host.STEP_DOWN, x, y, a.hold),
        host.step(host.STEP_UP, x, y, a.gap),
        host.step(host.STEP_DOWN, x, y, a.hold),
        host.step(host.STEP_UP, x, y, 0),
    ]
    n, r = host.send_plan(s, plan)
    return {
        "ok": host.FRAME.plan_done(r),
        "x": px,
        "y": py,
        "plan": n,
        "injector": r.get("status"),
        **target,
    }


DOUBLE_TAP = Command(
    name="double-tap",
    args_type=DoubleTapArgs,
    handler=double_tap,
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="two taps close together, as one gesture",
    manifest_routes={
        "double-tap": {
            "cli": ["double-tap"],
            "scope": "drive",
            "pos": ["C", "N"],
            "flags": {
                "--hold": "N",
                "--gap": "N",
                "--expect-visible": "T+",
                "--expect-gone": "T+",
                "--expect-change": "F",
                "--expect-navigated": "F",
                "--expect-contains": "F",
                "--expect-timeout": "W",
                "--step": "W",
                "--no-wait": "F",
                "--settle-timeout": "W",
                "--strict": "F",
            },
            "min_pos": 1,
        }
    },
    manifest_verbs={
        "double-tap": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.RENDER.double-tap.r_point",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 60,
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/input.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": ["double-tap", "free"],
            "skill": False,
            "cli_only": "Use code mode for typed device operations.",
            "not_in_skill": "Reference surface outside the agent quickstart.",
        }
    },
)


@dataclass(frozen=True, slots=True)
class PinchArgs:
    x: float | None = flag(None, "x", nargs="?", convert=float)
    y: float | None = flag(None, "y", nargs="?", convert=float)
    scale: float | None = flag(None, "scale", convert=float)
    ms: int | float | str = flag(
        600,
        "ms",
        nargs="?",
        help="duration: ms of app time (600), 1.5s, wall:8s",
        convert=Converter.MILLISECONDS,
    )
    ref: str | None = flag(
        None, "--ref", help="pinch around the centre of a current screen ref"
    )
    duration: int | float | str | None = flag(
        None, "--duration", help="duration with --ref", convert=Converter.MILLISECONDS
    )
    distance: float | None = flag(
        None,
        "--distance",
        help="start separation in points (default 60, or 160 for scale < 1)",
        convert=float,
    )
    angle: float = flag(
        0.0, "--angle", help="finger axis, degrees (0 = horizontal)", convert=float
    )


def pinch(a: PinchArgs | argparse.Namespace, host: Host) -> Result:
    """lab 2 glass phase N: two-finger pinch centred at (x, y); scale > 1 spreads the fingers (zoom in), < 1 pinches (zoom out)"""
    if isinstance(a, PinchArgs):
        a = argparse.Namespace(**asdict(a))
    s = host.live_session()
    if not (0.05 <= a.scale <= 20):
        raise host.Fail("usage", "scale must be in 0.05..20")
    sz = host.screen_size(s)
    o = host.scene_orientation(
        s
    )  # lab 2 C119: the centre in interface points (the finger axis turns with the display)
    a.ms = int(
        round(
            host.dur(
                getattr(a, "duration", None) or a.ms,
                "pinch duration",
                "ms",
                16,
                host.SWIPE_MAX_MS,
                n=host.session_time_scale(s),
            )
        )
    )
    if getattr(a, "ref", None) is not None:
        if a.x is not None or a.y is not None:
            raise host.Fail("usage", "pinch takes X Y or --ref REF")
        a.x = a.ref
    x, y, target = host.action_point(s, a, "pinch")
    plan = host.plan_pinch(
        *host.to_display(o, x, y, size=sz),
        a.scale,
        a.ms,
        a.distance,
        a.angle + {1: 0, 2: 180, 3: 90, 4: -90}[o],
        size=sz,
    )
    n, r = host.send_plan(
        s, plan, timeout=10 + a.ms / 1000.0 * host.session_time_scale(s)
    )
    return {
        "ok": host.FRAME.plan_done(r),
        "center": [x, y],
        **target,
        "scale": a.scale,
        "duration_ms": a.ms,
        "frames": host._frames(plan),
        "plan": n,
        "injector": r.get("status"),
    }


PINCH = Command(
    name="pinch",
    args_type=PinchArgs,
    handler=pinch,
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="two-finger pinch at (x, y): scale > 1 zooms in, < 1 out ",
    manifest_routes={
        "pinch": {
            "cli": ["pinch"],
            "scope": "drive",
            "pos": ["N", "N", "N", "N"],
            "flags": {
                "--distance": "N",
                "--angle": "N",
                "--expect-visible": "T+",
                "--expect-gone": "T+",
                "--expect-change": "F",
                "--expect-navigated": "F",
                "--expect-contains": "F",
                "--expect-timeout": "W",
                "--step": "W",
                "--ref": "W",
                "--duration": "W",
            },
            "min_pos": 1,
        }
    },
    manifest_verbs={
        "pinch": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 60,
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/input.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": ["pinch", "free"],
            "skill": False,
            "cli_only": "Use code mode for typed device operations.",
            "not_in_skill": "Reference surface outside the agent quickstart.",
        }
    },
)


@dataclass(frozen=True, slots=True)
class SwipeArgs:
    x1: float | None = flag(None, "x1", convert=float, nargs="?")
    y1: float | None = flag(None, "y1", convert=float, nargs="?")
    x2: float | None = flag(None, "x2", convert=float, nargs="?")
    y2: float | None = flag(None, "y2", convert=float, nargs="?")
    between: tuple[str, ...] | None = flag(
        None,
        "--between",
        nargs=2,
        metavar=("FROM_REF", "TO_REF"),
        help="swipe from one screen ref to another",
    )
    ms: int | float | str = flag(
        300,
        "ms",
        nargs="?",
        convert=Converter.MILLISECONDS,
        help="duration: ms of APP time (default 300), or 4s, app:4s, wall:64s (host time on a --time-scale device); 16 ms to 60 s of app time",
    )
    duration: int | float | str | None = flag(
        None,
        "--duration",
        convert=Converter.MILLISECONDS,
        help="the same as the positional ms",
    )
    ease: str | None = flag(
        None,
        "--ease",
        help="linear (default: constant speed), ease, ease-in, ease-out, ease-in-out or cubic-bezier(x1,y1,x2,y2)",
    )
    curve: str | None = flag(
        None,
        "--curve",
        choices=tuple(sorted(CURVES)),
        help="linear | ease (in and out) | pan (slows to a stop: no fling); the short form of --ease",
    )
    no_kick: bool = flag(
        False,
        "--no-kick",
        action="store_true",
        help=f"a slow or eased drag normally covers its first {int(KICK_PT)} pt in {int(KICK_MS)} ms of app time, so iOS reads a pan and not a "
        "long press; this keeps the resting start (for a long press then drag use hold --to)",
    )


def swipe(a: SwipeArgs | argparse.Namespace, host: Host) -> Result:
    if isinstance(a, SwipeArgs):
        a = argparse.Namespace(**asdict(a))
    refs = getattr(a, "between", None)
    if refs:
        if any(v is not None for v in (a.x1, a.y1, a.x2, a.y2)):
            raise host.Fail("usage", "swipe takes X1 Y1 X2 Y2 or --between REF REF")
        session = host.live_session()
        first, last = (host.resolve_ref(session, ref) for ref in refs)
        a.x1, a.y1 = first["c"]
        a.x2, a.y2 = last["c"]
    elif any(v is None for v in (a.x1, a.y1, a.x2, a.y2)):
        raise host.Fail("usage", "swipe takes X1 Y1 X2 Y2 or --between REF REF")
    raw = a.duration if a.duration is not None else a.ms
    curve_name = getattr(a, "curve", None)
    if curve_name and a.ease:
        raise host.Fail(
            "usage",
            "--curve and --ease both shape the swipe: give one (--curve linear|ease|pan, or --ease NAME)",
        )
    if curve_name:
        a.ease = CURVES[curve_name]
    kick = not getattr(a, "no_kick", False)
    if (
        host.parse_dur(raw, "swipe duration")[1] == "app"
    ):  # usage errors before the session check (wall: needs the session's scale)
        host.dur(raw, "swipe duration", "ms", 16, host.SWIPE_MAX_MS, n=1)
    host.plan_swipe(a.x1, a.y1, a.x2, a.y2, 300, a.ease)
    s = host.live_session()
    sz = host.screen_size(s)
    o = host.scene_orientation(s)  # lab 2 C119: interface points
    iw, ih = host.interface_size(o, size=sz)
    if not (
        0 <= a.x1 < iw and 0 <= a.y1 < ih
    ):  # DOGFOOD-3 F6: was ok:false and nothing else. The finger must go down on the
        host.point_check(
            iw, ih, (a.x1, a.y1), (a.x2, a.y2), verb="swipe"
        )  # screen; where it ends is left to the device, as before
    ms = int(
        round(
            host.dur(
                raw,
                "swipe duration",
                "ms",
                16,
                host.SWIPE_MAX_MS,
                n=host.session_time_scale(s),
            )
        )
    )  # lab 3 v122: was 10 000 ms
    plan = host.plan_swipe(a.x1, a.y1, a.x2, a.y2, ms, a.ease, kick)
    if o != 1:
        plan = host.plan_swipe(
            *host.to_display(o, a.x1, a.y1, size=sz),
            *host.to_display(o, a.x2, a.y2, size=sz),
            ms,
            a.ease,
            kick,
        )
    kicked = host.swipe_progress(
        math.hypot(a.x2 - a.x1, a.y2 - a.y1), ms, a.ease, kick
    )[1]
    # lab 5 r5: the plan runs on the device clock, so the host waits N times longer (a 4 s swipe at scale 16 timed out here)
    n, r = host.send_plan(
        s, plan, timeout=10 + ms / 1000.0 * host.session_time_scale(s)
    )
    out = {
        "ok": host.FRAME.plan_done(r),
        "from": [a.x1, a.y1],
        "to": [a.x2, a.y2],
        "duration_ms": ms,
        "ease": a.ease or "linear",
        "kick": {"pt": KICK_PT, "ms": KICK_MS} if kicked else None,
        "plan": n,
        "injector": r.get("status"),
    }
    if not out[
        "ok"
    ]:  # DOGFOOD-3 F6: a refusal always says what happened and what to run
        end_out = (
            ""
            if (0 <= a.x2 < iw and 0 <= a.y2 < ih)
            else f": its end point {a.x2:g},{a.y2:g} is outside the {int(iw):d}x{int(ih):d} screen (points, not pixels)"
        )
        out.update(
            error="device-failed",
            message="the device did not carry out the swipe (its input injector answered {!r}){}".format(
                r.get("status"), end_out
            ),
            next="frostline status   (is the app still up?), then the swipe again; frostline doctor --last if it repeats",
        )
    return out


SWIPE = Command(
    name="swipe",
    args_type=SwipeArgs,
    handler=swipe,
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE, Route.CODE_MODE)),
    examples=("frostline swipe 200 700 200 200   (scroll down)",),
    code_mode=CodeMode(
        (
            (
                ("x1", "number"),
                ("y1", "number"),
                ("x2", "number"),
                ("y2", "number"),
                ("ms?", "number"),
            ),
        ),
        "FrostlineResult",
        doc="Swipe from x1,y1 to x2,y2 in points over ms milliseconds (default 300). To scroll a list down, swipe upward.",
    ),
    manifest_routes={
        "swipe": {
            "cli": ["swipe"],
            "scope": "drive",
            "pos": ["N", "N", "N", "N", "N"],
            "flags": {
                "--duration": "N",
                "--ease": "W",
                "--expect-visible": "T+",
                "--expect-gone": "T+",
                "--expect-change": "F",
                "--expect-navigated": "F",
                "--expect-contains": "F",
                "--expect-timeout": "W",
                "--step": "W",
                "--no-wait": "F",
                "--settle-timeout": "W",
                "--strict": "F",
                "--curve": "W",
                "--no-kick": "F",
            },
        }
    },
    manifest_verbs={
        "swipe": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.RENDER.swipe.<lambda>",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 60,
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/input.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
                "frostline_tapjudge.py",
            ],
            "policy": ["swipe", "free"],
            "skill": False,
            "not_in_skill": "See the CLI help for this command.",
            "cli_only": "Use code mode for typed device operations.",
        }
    },
)


@dataclass(frozen=True, slots=True)
class TypeArgs:
    text: str | None = flag(None, "text", nargs="?")
    text2: str | None = flag(None, "text2", nargs="?", visibility=Visibility.HIDDEN)
    via: str | None = flag(None, "--via", choices=("hid", "text"))
    verify: bool = flag(True, "--no-verify", action="store_false")
    secret: bool = flag(
        False,
        "--secret",
        action="store_true",
        help="read the text from stdin; never echo or log it (lab 4 L4-0108)",
    )
    into: str | None = flag(
        None,
        "--into",
        metavar="LABEL",
        help='the field to type into, by the label look prints ("<secure field>" for a password field): it is tapped first unless it has focus',
    )
    locate: str | None = flag(
        None,
        "--locate",
        metavar="QUERY",
        help="locate the target field deterministically (acts only when score >= 0.8 and lead >= 0.2)",
    )
    index: int | None = flag(
        None,
        "--index",
        metavar="N",
        help="with --into: the Nth match (0 is the first)",
        convert=int,
    )
    into_wait: float = flag(
        5.0,
        "--into-wait",
        metavar="S",
        help="with --into: seconds to wait for the label (default 5)",
        convert=float,
    )
    submit: str | None = flag(
        None,
        "--submit",
        nargs="?",
        const="return",
        metavar="KEY",
        help="press KEY (default return) after the text",
    )
    replace: bool = flag(
        False,
        "--replace",
        action="store_true",
        help="select all in the field and delete it first, so the text replaces what was there (type otherwise follows it)",
    )
    check: bool = flag(
        True,
        "--no-check",
        action="store_false",
        help="skip the accessibility-tree check that the field received the text (lab 4 L4-0137; every HID type since L4-0138)",
    )


def type_text(
    a: TypeArgs | argparse.Namespace, host: Host, *, secret_text: str | None = None
) -> Result:
    """`type [TEXT] [--into LABEL] [--submit [KEY]]`: with --into the field is found by the label `look` prints and tapped first unless it
    already has focus; with --submit a key (return) is pressed after the text. Without either it is the plain typing below."""
    if isinstance(a, TypeArgs):
        a = argparse.Namespace(**asdict(a))
    if (
        getattr(a, "text2", None) is not None
    ):  # `type f1 "text"`: a ref and then the text
        import frostline_look as LK

        if not LK.is_ref(a.text) or getattr(a, "into", None):
            raise host.Fail(
                "usage",
                "type takes TEXT, or REF TEXT (a ref from `look --only fields`), not two words",
                next="frostline help type",
            )
        a.into, a.text, a.text2 = a.text, a.text2, None
    elif (
        getattr(a, "secret", False)
        and a.text is not None
        and not getattr(a, "into", None)
    ):  # `type --secret f1 < pass.txt`
        import frostline_look as LK

        if LK.is_ref(a.text):
            a.into, a.text = a.text, None
    located_hit = None
    if getattr(a, "locate", None) is not None:
        if getattr(a, "into", None) is not None:
            raise host.Fail(
                "usage",
                "type takes --into or --locate, not both",
                next="frostline help type",
            )
        import frostline_look as LK

        s0 = host.live_session()
        loc, rows = host._locate_on_screen(s0, a.locate, target="field")
        if not loc["resolved"]:
            raise host.Fail(
                "ambiguous",
                "locate {!r} is ambiguous (best score {:.2f}, need >= {:.1f} and lead >= {:.1f}): acted on nothing".format(
                    a.locate,
                    loc["candidates"][0]["score"] if loc["candidates"] else 0.0,
                    0.8,
                    0.2,
                ),
                query=a.locate,
                resolved=False,
                ambiguous=True,
                candidates=loc["candidates"],
                gen=loc.get("gen"),
                rows=[LK.public_row(x) for x in rows[:60]],
                next="pick a field ref from candidates above",
            )
        located_hit = loc["match"]
        a.into = located_hit["ref"]
    into, submit, replace = (
        getattr(a, "into", None),
        getattr(a, "submit", None),
        getattr(a, "replace", False),
    )
    if not into and not submit and not replace:
        return host._type_text(a, secret_text=secret_text)
    s = host.live_session()
    info = host._type_target(s, a) if into else None
    if replace:  # select everything in the field and delete it, so the text replaces what was there instead of following it
        for chord in ("cmd+a", "backspace"):
            host.cmd_key(
                argparse.Namespace(
                    name=chord,
                    count=1,
                    hold=None,
                    gap=None,
                    down=False,
                    up=False,
                    timeline=None,
                )
            )
        time.sleep(0.2)
    out = host._type_text(a, secret_text=secret_text)
    if replace:
        out["replaced"] = True
    if info:
        out["into"] = info
        if (
            info.get("secure")
            or str(info.get("label") or "").strip().lower() == host.SECURE_FIELD_LABEL
            or "secure" in str(info.get("cls") or "").lower()
        ):
            out["field_secure"] = True
        elif (
            out.get("field_secure") in (None, "unknown") and info.get("secure") is False
        ):
            out["field_secure"] = False
    if located_hit:
        out["located"] = located_hit
    if submit and out.get("ok", True):
        out["submit"] = host._submit_key(s, submit)
    return out


TYPE = Command(
    name="type",
    args_type=TypeArgs,
    handler=type_text,
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE, Route.CODE_MODE)),
    examples=(
        'frostline type "hello"',
        'frostline type "hello" --via hid',
        'frostline type "hello" --into "Message" --submit   (tap the field if it has no focus, type, press return)',
        'frostline type "new" --into "Name" --replace   (what was in the field is replaced)',
        'frostline type @e3~s1 "hello"   (@e3~s1 is a field ref from look --only or the last action)',
        "frostline type --secret --into Password --submit < password.txt",
        "frostline type --secret < password.txt   (from stdin; never echoed or logged)",
    ),
    code_mode=CodeMode(
        (
            (
                ("text", "string"),
                ("target?", "string"),
                ("submit?", "string"),
                ("replace?", "boolean"),
                ("via?", '"hid" | "text"'),
            ),
        ),
        "FrostlineResult",
        doc='Type text into the focused field, or into target (a field label or placeholder; tapped first unless it has focus). submit presses a key after typing ("return"); replace clears the field first. Short form: d.type("hello", {target: "Name"}).',
    ),
    manifest_routes={
        "type": {
            "cli": ["type"],
            "scope": "drive",
            "pos": ["T", "T"],
            "flags": {
                "--via": "W",
                "--no-verify": "F",
                "--no-check": "F",
                "--expect-visible": "T+",
                "--expect-gone": "T+",
                "--expect-change": "F",
                "--expect-navigated": "F",
                "--expect-contains": "F",
                "--expect-timeout": "W",
                "--step": "W",
                "--no-wait": "F",
                "--settle-timeout": "W",
                "--strict": "F",
                "--submit": "W",
                "--replace": "F",
                "--into": "T",
                "--locate": "T",
                "--index": "N",
                "--into-wait": "W",
            },
            "min_pos": 1,
        }
    },
    manifest_verbs={
        "type": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.RENDER.type.r_type",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 120,
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/input.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_look.py",
                "frostline_parser.py",
                "frostline_tapjudge.py",
            ],
            "policy": ["type", "free"],
            "skill": False,
            "not_in_skill": "See the CLI help for this command.",
            "cli_only": "Use code mode for typed device operations.",
        }
    },
)


@dataclass(frozen=True, slots=True)
class HoldArgs:
    x: float | str | None = flag(None, "x", convert=Converter.COORD_OR_REF)
    y: float | None = flag(None, "y", nargs="?", convert=float)
    ms: str = flag("1000", "--ms", help="hold before any move: 800ms, 20s (app time)")
    to: tuple[float, ...] | None = flag(
        None,
        "--to",
        nargs=2,
        metavar=("X2", "Y2"),
        help="then move there",
        convert=float,
    )
    move_ms: str = flag(
        "300", "--move-ms", help="the move takes this long (default 300ms)"
    )
    after_ms: str = flag(
        "0", "--after-ms", help="hold at X2 Y2 this long before lifting"
    )


def hold(a: HoldArgs | argparse.Namespace, host: Host) -> Result:
    """lab 4 L4-0155: one finger down at X Y, held --ms (app time), optionally moved to --to X2 Y2 over --move-ms (then held
    --after-ms), then up. Holds of any length fit one plan (stationary frames merge; a keep-alive frame every 250 ms)."""
    ms = host.parse_ms(a.ms, "--ms")
    s = host.live_session()
    x, y, target = host.action_point(s, a, "hold")
    path = [(0.0, x, y), (float(ms), x, y)]
    if a.to:
        mv = host.parse_ms(a.move_ms, "--move-ms")
        after = host.parse_ms(a.after_ms, "--after-ms")
        path += [(float(ms + mv), a.to[0], a.to[1])] + (
            [(float(ms + mv + after), a.to[0], a.to[1])] if after else []
        )
    sz = host.screen_size(s)
    o = host.scene_orientation(
        s
    )  # canon4.31: lab 2 C119 interface points, like tap/swipe/multitouch (L4-0157 too)
    path = [(t, *map(float, host.to_display(o, x, y, size=sz))) for t, x, y in path]
    plan, fm = host.plan_multitouch_fit([path], 16, size=sz)
    dur = path[-1][0]
    n, r = host.send_plan(
        s, plan, timeout=10 + dur / 1000.0 * host.session_time_scale(s)
    )
    return {
        "ok": host.FRAME.plan_done(r),
        "at": [x, y],
        **target,
        "hold_ms": ms,
        "to": a.to,
        "duration_ms": dur,
        "frames": host._frames(plan),
        "steps": len(plan),
        "plan": n,
        "injector": r.get("status"),
    }


HOLD = Command(
    name="hold",
    args_type=HoldArgs,
    handler=hold,
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    examples=(
        "frostline hold 105 165 --ms 20s   (a 20 s press: a joystick, a gas pedal)",
        "frostline hold 105 165 --ms 300 --to 186 110 --move-ms 500 --after-ms 15s   (drag, then keep it there)",
    ),
    manifest_routes={
        "hold": {
            "cli": ["hold"],
            "scope": "drive",
            "pos": ["C", "N"],
            "flags": {
                "--ms": "W",
                "--to": "N2",
                "--move-ms": "W",
                "--after-ms": "W",
                "--expect-visible": "T+",
                "--expect-gone": "T+",
                "--expect-change": "F",
                "--expect-navigated": "F",
                "--expect-contains": "F",
                "--expect-timeout": "W",
                "--step": "W",
                "--no-wait": "F",
                "--settle-timeout": "W",
                "--strict": "F",
            },
            "min_pos": 1,
        }
    },
    manifest_verbs={
        "hold": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 60,
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/input.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": ["hold", "free"],
            "skill": False,
            "not_in_skill": "See the CLI help for this command.",
            "cli_only": "Use code mode for typed device operations.",
        }
    },
)


@dataclass(frozen=True, slots=True)
class KeyArgs:
    name: str | None = flag(
        None,
        "name",
        nargs="?",
        help="a key or a chord: return, space, escape, left/right/up/down, shift, ctrl, alt, cmd, f1-f12, home, end, pageup, pagedown, a-z, 0-9; chords join with + (ctrl+left)",
    )
    count: int = flag(1, "--count", convert=int)
    hold: str | None = flag(
        None,
        "--hold",
        metavar="DUR",
        help="keep the key (or chord) down this long: 800ms, 1.5s (app time)",
    )
    gap: str | None = flag(
        None, "--gap", metavar="DUR", help="between repeats (default 40ms)"
    )
    down: bool = flag(False, "--down", action="store_true", help="press and leave down")
    up: bool = flag(
        False,
        "--up",
        action="store_true",
        help="release (NAME all = every key held with --down)",
    )
    timeline: str | None = flag(
        None,
        "--timeline",
        metavar="SPEC",
        help="KEY@START-END[,...] in ms or s, one schedule (overlapping holds)",
    )


def key(a: KeyArgs | argparse.Namespace, host: Host) -> Result:
    """lab 4 L4-0155: `frostline key NAME` taps a key (as before). NAME may be a chord (ctrl+left, up+left). --hold DUR keeps
    it down that long; --down presses and leaves it down (the session remembers it), --up releases (--up all = every held
    key); --timeline 'up@0-3000,left@1000-1800' plays overlapping holds on one schedule. Holds are app time: the injector
    schedules on the device's mach clock, which follows --time-scale (INFERRED from L3-0331)."""
    s = host.live_session()
    held = host._held(s)
    if a.timeline:
        if a.name or a.down or a.up:
            raise host.Fail("usage", "--timeline replaces NAME, --down and --up")
        events, names = host.parse_key_timeline(a.timeline)
        steps, total = host.plan_key_timeline(events)
        n, r = host.send_plan(
            s, steps, timeout=10.0 + total / 1000.0 * host.session_time_scale(s)
        )
        return {
            "ok": host.FRAME.plan_done(r),
            "timeline": names,
            "total_ms": total,
            "plan": n,
            "injector": r.get("status"),
        }
    if not a.name:
        raise host.Fail("usage", "key needs NAME (or --timeline)")
    if a.up and a.name.lower() == "all":
        chord = [(k, v) for k, v in held.items()]
    else:
        chord = host.key_chord(a.name)
    usages = [u for _, u in chord]
    hold = host.parse_ms(a.hold, "--hold") if a.hold is not None else None
    gap = host.parse_ms(a.gap, "--gap") if a.gap is not None else 40
    if a.down or a.up:
        if a.down and a.up:
            raise host.Fail("usage", "--down and --up together: use --hold")
        if a.count != 1 or hold is not None:
            raise host.Fail("usage", "--down/--up take no --count or --hold")
        if not usages:
            return {"ok": True, "released": [], "held": []}
        seq = usages if a.down else list(reversed(usages))
        steps = [
            host.step(
                host.STEP_KEY_DOWN if a.down else host.STEP_KEY_UP,
                delay=0,
                arg=0x07,
                reserved=u,
            )
            for u in seq
        ]
        n, r = host.send_plan(s, steps)
        for k, u in chord:
            if a.down:
                held[k] = u
            else:
                held.pop(k, None)
        try:
            host._held_path(s).write_text(json.dumps(held))
        except OSError:
            pass
        return {
            "ok": host.FRAME.plan_done(r),
            "key": "+".join(k for k, _ in chord),
            "state": "down" if a.down else "up",
            "held": sorted(held),
            "plan": n,
            "injector": r.get("status"),
        }
    if len(usages) == 1 and hold is None:
        n, r = host.send_plan(
            s, host.plan_keys(usages * a.count, gap_ms=gap)
        )  # the L4-0138 pacing for plain taps
        return {
            "ok": host.FRAME.plan_done(r),
            "key": a.name,
            "count": a.count,
            "plan": n,
            "injector": r.get("status"),
        }
    hold = hold or 0
    events, t = [], 0
    for _ in range(a.count):
        for u in usages:
            events.append((t, True, u))
        for u in reversed(usages):
            events.append((t + hold, False, u))
        t += hold + gap
    steps, total = host.plan_key_timeline(events)
    n, r = host.send_plan(
        s, steps, timeout=10.0 + total / 1000.0 * host.session_time_scale(s)
    )
    out = {
        "ok": host.FRAME.plan_done(r),
        "key": "+".join(k for k, _ in chord),
        "count": a.count,
        "hold_ms": hold,
        "plan": n,
        "injector": r.get("status"),
    }
    if held:
        out["held"] = sorted(held)
    return out


KEY = Command(
    name="key",
    args_type=KeyArgs,
    handler=key,
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE, Route.CODE_MODE)),
    examples=(
        "frostline key return",
        "frostline key left --hold 800ms",
        "frostline key ctrl+left",
        "frostline key --down up   (stays down until: frostline key --up up | --up all)",
        "frostline key --timeline 'up@0-3000,left@1000-1800'   (accelerate, steer left for 0.8 s)",
    ),
    code_mode=CodeMode(
        ((("name", "string"), ("count?", "number"), ("hold?", "string")),),
        "FrostlineResult",
        doc='Press a keyboard key by name (return, backspace, escape, tab, space, up, down, left, right, a letter or digit). count repeats it; hold keeps it down ("500ms"). Short form: d.key("return").',
    ),
    manifest_routes={
        "key": {
            "cli": ["key"],
            "scope": "drive",
            "pos": ["W"],
            "flags": {
                "--count": "N",
                "--hold": "W",
                "--gap": "W",
                "--down": "F",
                "--up": "F",
                "--timeline": "W",
                "--expect-visible": "T+",
                "--expect-gone": "T+",
                "--expect-change": "F",
                "--expect-navigated": "F",
                "--expect-contains": "F",
                "--expect-timeout": "W",
                "--step": "W",
                "--no-wait": "F",
                "--settle-timeout": "W",
                "--strict": "F",
            },
        }
    },
    manifest_verbs={
        "key": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.RENDER.key.<lambda>",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 60,
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/input.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": ["key", "free"],
            "skill": False,
            "not_in_skill": "See the CLI help for this command.",
            "cli_only": "Use code mode for typed device operations.",
        }
    },
)


@dataclass(frozen=True, slots=True)
class TapLabelArgs:
    label: str | None = flag(None, "label")
    contains: bool = flag(False, "--contains", action="store_true")
    exact: bool = flag(
        False,
        "--exact",
        action="store_true",
        help="match the whole label (the default; the opposite of --contains)",
    )
    index: int | None = flag(None, "--index", convert=int, group="selection")
    unique: bool = flag(
        False,
        "--unique",
        action="store_true",
        help="require exactly one visible match without scrolling or ranking candidates",
        group="selection",
    )
    wait: int | float | str = flag(
        0,
        "--wait",
        help="keep looking up to S app seconds (wall:S = host seconds)",
        convert=Converter.DURATION,
    )
    hold: int = flag(80, "--hold", convert=int)
    no_settle: bool = flag(
        False,
        "--no-settle",
        action="store_true",
        help="lab 2 C60: tap the first read (no wait for the screen to settle)",
    )
    drawn: bool = flag(
        False,
        "--drawn",
        action="store_true",
        help="lab 4 L4-0138: only matches drawn on screen (ink in the frame, or OCR)",
    )
    allow_occluded: bool = flag(
        False,
        "--allow-occluded",
        action="store_true",
        help="canon4.24: also tap a match the keyboard covers (as before)",
    )
    strict_hit: bool = flag(
        False,
        "--strict-hit",
        action="store_true",
        help="lab 2 t115: fail (occluded) when every match is covered by another view (hit false), as XCUITest refuses; default: wait, then tap and warn (occluded_tap)",
    )
    scroll: int = flag(
        0,
        "--scroll",
        metavar="N",
        help=f"perf(ax): when no match is on screen, scroll up to N pages (at most {SCROLL_MAX_PAGES}) and look again after each. A default read lists only the visible part of a long list. The largest visible scroll view moves, the way its own content offset says (right in any orientation); the search ends at the end of that view's content or when a page does not move it, not when labels repeat. The view stays where the search stops, found or not; the result's scroll says where (pages, stopped, offset). Default 0: look at the screen as it is",
        convert=int,
    )
    scroll_dir: str = flag(
        "down",
        "--scroll-dir",
        choices=("down", "up"),
        help="with --scroll: down = later content (the default), up = earlier content, along the scroll view's own axis",
    )


def status_band(host: Host, session: dict, nodes: list[dict], y: float) -> float:
    """Return the portrait band only when the device profile and visible UI confirm it."""
    if host.scene_orientation(session) in (3, 4):
        return 0.0
    try:
        profile = host.DEV.resolve_type(
            host.session_device_type(session)["id"], devices=host._devices_dir()
        )
    except ValueError:
        return 0.0
    band = float(profile.get("chrome", {}).get("status_bar_height") or 0)
    if not band or y >= band:
        return 0.0
    if any(
        node.get("vis")
        and str(node.get("cls", "")).startswith(("_UIStatusBar", "UIStatusBar"))
        for node in nodes
    ):
        return band
    windows = host.get_tree(session).get("windows") or ()
    for window in windows:
        if window.get("hidden") is not False or window.get("alpha", 0) <= 0:
            continue
        if window.get("cls") in (
            "FSBBandWindow",
            "UIStatusBarWindow",
            "_UIStatusBarWindow",
        ):
            return band
        frame = window.get("f") or ()
        if (
            window.get("level") == 1000
            and len(frame) == 4
            and frame[1] == 0
            and 0 < frame[3] <= band
        ):
            return band
    return 0.0


def below_status_bar(
    node: dict, y: float, band: float, label: str, fail: Callable[..., Exception]
) -> tuple[float, str | None]:
    if not band:
        return y, None
    _, top, _, height = node["f"]
    bottom = top + height
    if bottom - band < 4 and node.get("hit") is not True:
        raise fail(
            "occluded",
            f"{label!r} lies under the status bar, where a tap goes to the system",
            blocked_by="system-overlay",
            frames=[node.get("f")],
        )
    if bottom > band:
        depth = max(band, top)
        return (
            depth + bottom
        ) / 2, f"y {y:g} is under the status bar (band {band:g} pt): tapped below it"
    # UIKit already confirmed the receiver. Use the bottom half of the node.
    return (y + bottom) / 2, None


def tap_label(a: TapLabelArgs | argparse.Namespace, host: Host) -> Result:
    if isinstance(a, TapLabelArgs):
        a = argparse.Namespace(**asdict(a))
    if host.FRAME.frame_step_hold(host._frame_cli(), host.read_session() or {}):
        # lab 3 v181: the tree cannot answer while a frame-step take holds the clock
        raise host.Fail(
            "usage",
            "tap-label reads the screen, and a frame-step take holds the device clock: use tap X Y (frostline take "
            "--frame-step turns tap-label steps into points before it starts)",
            next="frostline take DIR --frame-step 60 --step 'tap-label \"General\"'",
        )
    s = host.live_session()
    hits, nodes = host.find_nodes(s, a)
    scroll_report = None
    unique = getattr(a, "unique", False)
    if not hits and not unique and getattr(a, "scroll", 0):
        hits, nodes, scroll_report = host.scroll_find(s, a)
    scrolled = (scroll_report or {}).get("pages", 0)
    if not hits:
        raise host.Fail(
            "not-found",
            f"no visible node labelled {a.label!r}{host.scroll_note(scroll_report)}",
            visible=[x["label"] for x in host.compact(nodes)][:60],
            **({"scroll": scroll_report} if scroll_report else {}),
        )
    if unique and len(hits) != 1:
        raise host.Fail(
            "ambiguous",
            "expected one visible match",
            count=len(hits),
            candidates=CU.selection_candidates(hits),
        )
    # exact matches first, then the topmost (latest in window-level / subview order), button nodes preferred
    allow_covered = not unique and getattr(a, "allow_occluded", False)
    covered_by, covered_nodes = [], set()

    def candidates(
        hits: list[dict[str, Any]], nodes: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        pool = [
            n
            for n in hits
            if not (
                str(n.get("cls", "")).endswith("AccessibilityElement")
                and list(n.get("f") or [])[:2] == [0, 0]
            )
        ] or hits
        # Check the receiver before exact-match and button ranking. A covered label
        # must not hide a matching control that can take the touch.
        if not allow_covered:
            host.hit_annotate(s, nodes, pool)
            for node in pool:
                if node.get("hit") is False:
                    covered_nodes.add((node.get("i"), tuple(node.get("c") or ())))
                    receiver = host._tap_receiver(nodes, node)
                    if receiver not in covered_by and len(covered_by) < 6:
                        covered_by.append(receiver)
            pool = [n for n in pool if n.get("hit") is not False] or pool
        exact = [
            n
            for n in pool
            if host.fold_label(a.label)
            in [host.fold_label(n.get(k, "")) for k in ("label", "text", "id")]
        ]
        pool = exact or pool
        alert = [
            n
            for n in pool
            if n.get("synthetic") == "system-alert" and host._tap_actionable(n)
        ]
        hosted = [n for n in pool if n.get("synthetic") == "hosted"]
        return alert or [n for n in hosted if not n.get("noint")] or hosted or pool

    def pick(pool: list[dict[str, Any]]) -> dict[str, Any]:
        actionable = [n for n in pool if host._tap_actionable(n)]
        choices = actionable or pool
        if not allow_covered and a.index is None:
            choices = [n for n in choices if n.get("hit") is True] or choices
        return (
            choices[a.index]
            if a.index is not None and a.index < len(choices)
            else choices[-1]
        )

    pool = candidates(hits, nodes)
    if not unique and not allow_covered and all(n.get("hit") is False for n in pool):
        end = time.time() + max(float(a.wait or 0), 2.0)
        while time.time() < end and all(n.get("hit") is False for n in pool):
            time.sleep(0.5)
            refreshed, tree = host.find_nodes(
                s, argparse.Namespace(**dict(vars(a), wait=0))
            )
            if refreshed:
                hits, nodes = refreshed, tree
                pool = candidates(hits, nodes)
    # canon4.24 (wave 4, root rule): prefer a visible, hit-testable match. A match under the keyboard (or a window above its own)
    # would tap the keyboard instead (MEASURED wave 4: Amperfy's Login at y=634 under the top key row at y=617 typed "ttt";
    # PocketDex+ the same). Covered matches go last; when every match is covered the content above the keyboard is scrolled
    # up (twice at most) and the tree read again; still covered = Fail('occluded'), never a tap on the keyboard.
    # --allow-occluded: as before.
    occ_info = None
    if not getattr(a, "allow_occluded", False):
        for attempt in range(3):
            occ = host.occluders(nodes)
            cov = {id(n): host._covered(nodes, n, occ) for n in pool}
            clear = [n for n in pool if not cov[id(n)]]
            if clear or not occ:
                if len(clear) < len(pool):
                    occ_info = {
                        "skipped_covered": len(pool) - len(clear),
                        "scrolled": attempt,
                    }
                pool = clear or pool
                break
            if unique or attempt == 2:
                raise host.Fail(
                    "occluded",
                    "{!r} is only under the {}{}".format(
                        a.label,
                        sorted({v for v in cov.values() if v})[0],
                        "" if unique else "; scrolled twice and it stayed covered",
                    ),
                    frames=[n.get("f") for n in pool][:6],
                )
            sw, sh = host.screen_size(s)
            top = (
                min(f[1] for f, _, why in occ if why == "keyboard")
                if any(w == "keyboard" for _, _, w in occ)
                else sh * 0.6
            )
            target = pool[-1]["c"][1]
            dy = min(max(target - (top - 80), 120), top - 140)
            x = sw / 2
            y0 = max(min(top - 40, target), 200)
            host.send_plan(s, host.plan_swipe(x, y0, x, max(y0 - dy, 100), 350))
            time.sleep(0.8)
            hits, nodes = host.find_nodes(
                s, argparse.Namespace(**dict(vars(a), wait=0))
            )
            pool = candidates(hits, nodes)
            if not pool:
                raise host.Fail(
                    "not-found",
                    f"no visible node labelled {a.label!r} after scrolling it out from under the keyboard",
                )
    node = pick(pool)
    # lab 2 C60: tap once what is on screen has stopped moving. The ui-tree frame is the model frame, final as soon as a sheet starts
    # presenting, while the sheet is still sliding into place (MEASURED canon4.17 seal A and lab 2 t21cvn3/4: a script-driven app's "Share via"
    # tapped the moment it appeared, the system share sheet never came up: core step 7 "Copy not visible"). Give the target
    # area time to settle, re-read the node, and flag a target that was moving when the wait ran out.
    settle = {"waited_ms": 0, "stable": None}
    target_animating = False
    if not getattr(a, "no_settle", False):
        sz = host.screen_size(s)
        target_tiles = host.tiles_in(node["f"], size=sz)
        w = host.watch_screen(
            s,
            host.SETTLE_QUIET_S,
            host.TAP_SETTLE_S,
            loops=False,
            watch=target_tiles or None,
        )
        settle.update(waited_ms=w["wall_ms"], stable=w["settled"])
        target_animating = not w["settled"] and bool(
            w["moving"].get("box") or w["moving"]["tiles"]
        )
        refreshed, tree = host.find_nodes(
            s, argparse.Namespace(**dict(vars(a), wait=0, drawn=False))
        )
        if unique and (
            len(refreshed) != 1 or not CU.same_selection(node, refreshed[0])
        ):
            raise host.Fail(
                "selection-changed", "the unique candidate changed while settling"
            )
        if refreshed:
            fresh_pool = candidates(refreshed, tree)
            if not allow_covered:
                occ = host.occluders(tree, size=sz)
                fresh_pool = [
                    candidate
                    for candidate in fresh_pool
                    if not host._covered(tree, candidate, occ)
                ]
                if not fresh_pool:
                    raise host.Fail(
                        "occluded",
                        f"{a.label!r} moved under the keyboard before the tap",
                        covered_by=[{"cls": "keyboard"}],
                    )
            was = node.get("drawn")
            node, nodes = pick(fresh_pool), tree
            if getattr(
                a, "drawn", False
            ):  # L4-0138: the settled frame decides; an OCR verdict carries over
                node["drawn"] = (
                    host.node_drawn(host.frame_bytes(s), node, size=sz) or was
                )
    import frostline_tapjudge as TJ

    occluded_tap = None
    receiver = (
        host._tap_receiver(nodes, node)
        if not allow_covered and node.get("hit") is False
        else None
    )
    own_field = TJ.own_field(receiver, node)
    if receiver and not own_field:
        who = (
            "{} {!r}".format(receiver["cls"], receiver["label"])
            if receiver.get("label")
            else receiver["cls"]
        )
        if unique or getattr(a, "strict_hit", False):
            raise host.Fail(
                "occluded",
                f"{a.label!r} is covered by {who}",
                covered_by=[receiver],
                frames=[node.get("f")],
            )
        occluded_tap = f"not hittable: the touch goes to {who}"
    x, y = node["c"]
    moved = None
    if not allow_covered:
        band = status_band(host, s, nodes, y)
        y, moved = below_status_bar(node, y, band, a.label, host.Fail)
    n, r = host.send_plan(s, host.plan_tap(x, y, a.hold))
    out = {
        "ok": r.get("status") == "done",
        "label": None if node.get("secure") else node.get("label") or node.get("text"),
        "cls": node["cls"],
        "tap": [x, y],
        "frame": node["f"],
        "candidates": len(hits),
        "plan": n,
        "injector": r.get("status"),
        "settle": settle,
    }
    if host.GFLAGS["verbose"]:
        from frostline_look import hosted_owner

        out.update(hosted_owner(node))
    if target_animating:
        out["target_animating"] = True
    if occ_info:
        out["occlusion"] = occ_info
    if scrolled:
        out["scrolled"] = scrolled
        out["scroll"] = scroll_report
    if covered_by:
        out["covered_by"] = covered_by
    if covered_nodes and node.get("hit") is not False:
        out["skipped_unhittable"] = len(covered_nodes)
    if node.get("hit") is True or own_field:
        out["selected_hittable"] = True
    if moved:
        out["hit_moved"] = moved
    if occluded_tap:
        out["occluded_receiver"] = receiver
        out["occluded_tap"] = occluded_tap  # lab 2 t115: a warning, the tap was sent
    if "drawn" in node:
        out["drawn"] = node["drawn"]
    return out


TAP_LABEL = Command(
    name="tap-label",
    args_type=TapLabelArgs,
    handler=tap_label,
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    examples=(
        'frostline tap-label "Settings"',
        'frostline tap-label "Sign" --contains --wait 5',
    ),
    manifest_routes={
        "tap-label": {
            "cli": ["tap-label"],
            "scope": "drive",
            "pos": ["T"],
            "flags": {
                "--contains": "F",
                "--index": "N",
                "--unique": "F",
                "--wait": "N",
                "--hold": "N",
                "--no-settle": "F",
                "--drawn": "F",
                "--expect-visible": "T+",
                "--expect-gone": "T+",
                "--expect-change": "F",
                "--expect-navigated": "F",
                "--expect-contains": "F",
                "--expect-timeout": "W",
                "--step": "W",
                "--no-wait": "F",
                "--settle-timeout": "W",
                "--strict": "F",
                "--scroll": "N:50",
                "--scroll-dir": "W",
                "--exact": "F",
                "--allow-occluded": "F",
                "--strict-hit": "F",
            },
            "min_pos": 1,
        }
    },
    manifest_verbs={
        "tap-label": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.RENDER.tap-label.r_taplabel",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 60,
            },
            "kit": [
                "frostline.py",
                "frostline_cliux.py",
                "frostline_commands/host.py",
                "frostline_commands/input.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_look.py",
                "frostline_parser.py",
                "frostline_tapjudge.py",
            ],
            "policy": ["tap-label", "free"],
            "skill": True,
            "cli_only": "Use code mode for typed device operations.",
        }
    },
)


@dataclass(frozen=True, slots=True)
class BackArgs:
    timeout: int | float = flag(15, "--timeout", convert=float)


def back(a: BackArgs | argparse.Namespace, host: Host) -> Result:
    """One navigation step back, never two. Tap the navigation bar's back item (else a visible "Back"/"Go back"
    control); with none on screen, send one left-edge swipe instead. Then wait for the NAVIGATION to change in the UI tree
    (nav_changed: the back controls or the nav-bar title, or the labels with Jaccard < 0.6). lab 4 t95: pixels alone are no
    longer success: the founder's `back` reported ok after a pixel change with no navigation (a false pass). A screen whose
    pixels changed (>= BACK_CHANGE_SHARE) but whose tree did not is the distinct error not-navigated (exit 15). lab 4 L4-0108: the old fallback sent an edge swipe whenever the
    labels still looked alike after 2.5 s, and when the tap had already popped (a ticketing app: the event page and home share most
    labels) that swipe popped a second screen. A pop that starts on the tap and completes only on the next input
    (drive.py, lab 3 canon1/2) now gets a non-navigating input: a tap on the status bar (at most scroll-to-top)."""
    s = host.live_session()
    nodes = host.get_tree(s).get("nodes", [])
    hits, kind = host.back_nodes(nodes)
    before_nodes = nodes
    # active-density r7: the activity signal (prepared CA updates that damaged the screen), never a frame
    before_count = host.present_count(s)
    seen_px = [0.0]
    t0 = time.time()
    if hits:
        x, y = hits[-1]["c"]
        n, r = host.send_plan(s, host.plan_tap(x, y))
        how, target = (
            kind,
            {
                "tap": [x, y],
                "label": host._name(hits[-1]) or None,
                "cls": hits[-1].get("cls"),
            },
        )
    else:
        o = host.scene_orientation(s)
        edge, (x0, y0, x1, y1) = host.back_edge(o, size=host.screen_size(s))
        n, r = host.send_plan(s, host.plan_swipe(x0, y0, x1, y1, 200))
        how, target = "edge-swipe", {"swipe": edge, "orientation": o}
    if r.get("status") != "done":
        raise host.Fail(
            "device-failed",
            "input not delivered: the device answered {}".format(r.get("status")),
            how=how,
            next="frostline status   (is the app still up?), then repeat the input",
            **target,
        )

    sz = host.screen_size(s)

    def damage_share() -> float:
        """the share of the screen below the status rows the last damage covered, 0 when nothing changed since the input"""
        act = host.screen_activity(s)
        if not act or act["count"] == before_count:
            return 0.0
        x, y, w, h = act["box"]
        y0 = max(y, host.STATUS_ROWS)
        rows = max(0, y + h - y0)
        return (w * rows) / float(sz[0] * max(1, sz[1] - host.STATUS_ROWS))

    def changed() -> tuple[str | None, float]:
        px = damage_share()
        seen_px[0] = max(seen_px[0], px)
        return host.nav_changed(before_nodes, host.get_tree(s).get("nodes", [])), px

    def wait_change(limit: float) -> tuple[str | None, float]:
        deadline = time.time() + limit
        last: tuple[str | None, float] = (None, 0.0)
        read_sha, read_at = None, 0.0
        while time.time() < deadline:
            sha = host.present_count(s)
            if sha != read_sha or time.time() - read_at >= host.BACK_TREE_EVERY_S:
                px = damage_share()
                seen_px[0] = max(seen_px[0], px)
                read_sha, read_at = sha, time.time()
                last = (
                    host.nav_changed(before_nodes, host.get_tree(s).get("nodes", [])),
                    px,
                )
                if last[0]:
                    return last
                continue  # the tree read took a while: sample the screen again at once
            time.sleep(host.BACK_SAMPLE_S)
        # Sparse polling can miss a completed pop just before the deadline.
        return changed()

    by, px = wait_change(host.BACK_FIRST_S)
    nudged = False
    if not by and how != "edge-swipe":
        host.send_plan(s, host.plan_tap(sz[0] / 2.0, 12))
        nudged = True
        by, px = wait_change(max(1.0, a.timeout))
    elif not by:
        by, px = wait_change(max(1.0, a.timeout - host.BACK_FIRST_S))
    out = {
        "ok": bool(by),
        "how": how + ("+nudge" if nudged else ""),
        "changed_by": by,
        "navigated": bool(by),
        "changed_share": round(max(px, seen_px[0]), 3),
        "navigation_inputs": 1,
        "back_s": round(time.time() - t0, 2),
        "plan": n,
        **target,
    }
    if by:  # let the transition finish so the next command sees the destination, not the animation
        deadline, last, since = time.time() + 3.0, None, time.time()
        step = host.BACK_SAMPLE_S
        while time.time() < deadline:
            cur = host.present_count(s)
            if cur is None or cur != last:
                last, since = cur, time.time()
            elif time.time() - since >= host.BACK_QUIET_S:
                break
            time.sleep(step)
        out["settled_s"] = round(time.time() - t0, 2)
    if not by and seen_px[0] >= host.BACK_CHANGE_SHARE:
        raise host.Fail(
            "not-navigated",
            "the screen changed but did not navigate back (its back controls, title and labels are the "
            "same)",
            screen_changed=True,
            **out,
        )
    if not by and how == "edge-swipe":
        # DOGFOOD-3 F5: no back control on screen and the edge swipe changed nothing: there is nothing to go back to (an
        # app's only screen). That is the answer the docs promise, not-navigated (exit 15), not a timeout that reads like
        # a stuck app
        raise host.Fail(
            "not-navigated",
            "nothing to go back to: this screen has no back control and one edge swipe did not change it",
            screen_changed=False,
            next="frostline ui-tree --compact   (what is on this screen)",
            **out,
        )
    if not by:
        raise host.Fail(
            "timeout",
            "the screen did not change after one back step",
            screen_changed=False,
            **out,
        )
    return out


BACK = Command(
    name="back",
    args_type=BackArgs,
    handler=back,
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE, Route.CODE_MODE)),
    code_mode=CodeMode(
        ((("timeout?", "number"),),),
        "FrostlineResult",
        doc="Go back one screen (the navigation back button or the edge swipe). timeout bounds the wait for the change, in seconds.",
    ),
    manifest_routes={
        "back": {
            "cli": ["back"],
            "scope": "drive",
            "pos": [],
            "flags": {
                "--timeout": "N",
                "--expect-visible": "T+",
                "--expect-gone": "T+",
                "--expect-change": "F",
                "--expect-navigated": "F",
                "--expect-contains": "F",
                "--expect-timeout": "W",
                "--step": "W",
                "--no-wait": "F",
                "--settle-timeout": "W",
                "--strict": "F",
            },
        }
    },
    manifest_verbs={
        "back": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.RENDER.back.<lambda>",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 300,
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/input.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": ["back", "free"],
            "skill": False,
            "not_in_skill": "See the CLI help for this command.",
            "cli_only": "Use code mode for typed device operations.",
        }
    },
)

COMMANDS = (ROTATE, DOUBLE_TAP, PINCH, SWIPE, TYPE, HOLD, KEY, TAP_LABEL, BACK)
