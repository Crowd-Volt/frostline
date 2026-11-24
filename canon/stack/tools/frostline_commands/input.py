"""CLI declarations and effects for input."""

import argparse
import json
import math
import time
from collections.abc import Callable
from dataclasses import asdict
from typing import Any

import frostline_cliux as CU

from .defaults import KICK_MS as KICK_MS
from .defaults import KICK_PT as KICK_PT
from .defaults import SCROLL_MAX_PAGES as SCROLL_MAX_PAGES
from .host import Host
from .schema import Result
from .specs import BACK as BACK
from .specs import CURVES as CURVES
from .specs import DOUBLE_TAP as DOUBLE_TAP
from .specs import HOLD as HOLD
from .specs import KEY as KEY
from .specs import PINCH as PINCH
from .specs import ROTATE as ROTATE
from .specs import SWIPE as SWIPE
from .specs import TAP_LABEL as TAP_LABEL
from .specs import TYPE as TYPE
from .specs import BackArgs as BackArgs
from .specs import DoubleTapArgs as DoubleTapArgs
from .specs import HoldArgs as HoldArgs
from .specs import KeyArgs as KeyArgs
from .specs import PinchArgs as PinchArgs
from .specs import RotateArgs as RotateArgs
from .specs import SwipeArgs as SwipeArgs
from .specs import TapLabelArgs as TapLabelArgs
from .specs import TypeArgs as TypeArgs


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
