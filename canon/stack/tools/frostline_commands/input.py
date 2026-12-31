"""CLI declarations and effects for input."""

import argparse
import time

from .defaults import SCROLL_MAX_PAGES as SCROLL_MAX_PAGES
from .host import Host
from .schema import Result
from .specs import GESTURE as GESTURE
from .specs import KEY as KEY
from .specs import ROTATE as ROTATE
from .specs import SWIPE as SWIPE
from .specs import TYPE as TYPE
from .specs import GestureArgs as GestureArgs
from .specs import RotateArgs as RotateArgs
from .specs import TypeArgs as TypeArgs

# How long `device rotate` waits for the app to follow, in app seconds (its --wait had no user: census delete).
ROTATE_WAIT_S = 3.0


def core_only(a: object, host: Host) -> Result:
    """swipe, key, type, find, gesture drag|multitouch, tap with a label and device rotate are served by the Go core
    (canon/go/service/verbs); this CLI only declares their arguments. The core runs `rotate` below as its `_runtime device` step."""
    raise host.Fail(
        "usage",
        "swipe, key, type, find, tap LABEL, gesture drag, gesture multitouch and device rotate run through the Go core",
        next=host.ERR.Step(hint="use the installed command"),
    )


def rotate(a: RotateArgs | argparse.Namespace, host: Host) -> Result:
    """lab 2 C170: set the device orientation (the injector publishes it as backboardd does; the FrontBoard host turns the app's
    scene when the app supports it). Waits up to --wait seconds for the interface orientation to settle."""
    assert a.orientation is not None  # required positional
    name = a.orientation.lower()
    # the core's usage check took a name or 1..6
    d = host.DEVICE_ORIENTATIONS.get(name) or int(name)
    s = host.live_session()
    before = host.scene_orientation(s)
    n, r = host.send_plan(s, [host.step(host.STEP_DEVICE_ORIENTATION, arg=d)])
    expect = (
        host.interface_for(s, d) if 1 <= d <= 4 else 0
    )  # #2612: interface = device, as in UIKit
    ts = host.session_time_scale(s)
    # face up/down keep the interface
    after, deadline = before, time.time() + (ROTATE_WAIT_S if expect else 0.5) * ts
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
        "ok": host.FRAME.plan_done(r),
        "device": names[d],
        "interface": iface.get(after, after),
        "interface_before": iface.get(before, before),
        "followed": after == expect if expect else None,
        "plan": n,
        "injector": r.get("status"),
    }


def pinch(a: argparse.Namespace, host: Host) -> Result:
    """lab 2 glass phase N: two-finger pinch centred at (x, y); scale > 1 spreads the fingers (zoom in), < 1 pinches (zoom out)"""
    s = host.live_session()
    if not (0.05 <= a.scale <= 20):
        raise host.Fail("usage", "scale must be in 0.05..20")
    sz = host.screen_size(s)
    # lab 2 C119: the centre in interface points (the finger axis turns with the display)
    o = host.scene_orientation(s)
    ts = host.session_time_scale(s)
    dur = host.dur(a.ms, "pinch duration", "ms", 16, host.SWIPE_MAX_MS, n=ts)
    a.ms = int(round(dur))
    x, y, target = host.action_point(s, a, "pinch")
    plan = host.plan_pinch(
        *host.to_display(o, x, y, size=sz),
        a.scale,
        a.ms,
        None,
        {1: 0, 2: 180, 3: 90, 4: -90}[o],
        size=sz,
    )
    n, r = host.send_plan(s, plan, timeout=10 + a.ms / 1000.0 * ts)
    return {
        "ok": host.FRAME.plan_done(r),
        "center": [x, y],
        **target,
        "scale": a.scale,
        "duration_ms": a.ms,
        "frames": host._frames(plan),
        "plan": n,
        "injector": r.get("status"),
        # the app read it late, and the fingers waited for it
        **({"stretched_ms": r["stretched_ms"]} if r.get("stretched_ms") else {}),
    }


def gesture(a: GestureArgs, host: Host) -> Result:
    """`gesture pinch X Y SCALE [--ms N]` runs here; `gesture drag` and `gesture multitouch` are the Go core's."""
    if a.kind != "pinch":
        return core_only(a, host)
    try:
        values = tuple(a.values)
        if len(values) != 3:
            raise ValueError
        x, y, scale = (float(value) for value in values)
    except ValueError:
        raise host.Fail(
            "usage",
            "gesture pinch takes X Y SCALE",
            next=host.ERR.Step(
                "gesture",
                "pinch",
                "--help",
                hint="for example 201 437 1.5: the middle, and how far the fingers move apart",
            ),
        ) from None
    return pinch(argparse.Namespace(x=x, y=y, scale=scale, ms=a.ms), host)


def back(a: argparse.Namespace, host: Host) -> Result:
    """One navigation step back, never two. Tap the navigation bar's back item (else a visible "Back"/"Go back"
    control); with none on screen, send one left-edge swipe instead. Then wait for the NAVIGATION to change in the UI tree
    (nav_changed: the back controls or the nav-bar title, or the labels with Jaccard < 0.6). lab 4 t95: pixels alone are no
    longer success: the founder's `back` reported ok after a pixel change with no navigation (a false pass). A screen whose
    pixels changed (>= BACK_CHANGE_SHARE) but whose tree did not is the distinct error not-navigated (exit 15). lab 4 L4-0108: the old fallback sent an edge swipe whenever the
    labels still looked alike after 2.5 s, and when the tap had already popped (a ticketing app: the event page and home share most
    labels) that swipe popped a second screen. A pop that starts on the tap and completes only on the next input
    (drive.py, lab 3 canon1/2) now gets a non-navigating input: a tap on the status bar (at most scroll-to-top)."""
    s = host.live_session()
    # density-6: a push sliding in hides its back control or lies over it: read again when quiet
    for quiet in (False, True):
        before = host.get_tree(s)
        nodes = before.get("nodes", [])
        try:
            hit, kind = host.back_choice(s, nodes)
        except host.Fail as e:
            if quiet or e.kind != "occluded":
                raise
            hit = None
        if hit or quiet:
            break
        end, last, at = time.time() + 3.0, host.present_count(s), time.time()
        while last is not None and time.time() < min(end, at + host.BACK_QUIET_S):
            time.sleep(host.BACK_SAMPLE_S)
            if (cur := host.present_count(s)) != last:
                last, at = cur, time.time()
    hits = [hit] if hit else []
    missing = [""]  # what the newest look did not read
    blank = [False]  # both looks are whole and have nothing to compare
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
            next=host.ERR.Step(
                "status", hint="is the app still up? Then repeat the input"
            ),
            **target,
        )

    sz = host.screen_size(s)

    def damage_share() -> float:
        """the share of the screen below the status rows the last damage covered, 0 when nothing changed since the input"""
        act = host.screen_activity(s)
        if not act or act["count"] == before_count:
            return 0.0
        x, y, w, h = act["box"]
        top = host.status_rows(*sz)
        y0 = max(y, top)
        rows = max(0, y + h - y0)
        return (w * rows) / float(sz[0] * max(1, sz[1] - top))

    def navigated() -> str | None:
        tree = host.get_tree(s)
        missing[0] = host.H.unread(tree) or host.H.unread(before)
        blank[0] = (
            not missing[0]
            and host.nav_blank(before.get("nodes", []))
            and host.nav_blank(tree.get("nodes", []))
        )
        return host.nav_proven(before, tree)

    def changed() -> tuple[str | None, float]:
        px = damage_share()
        seen_px[0] = max(seen_px[0], px)
        return navigated(), px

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
                last = (navigated(), px)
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
    if not by:  # one more window after the nudge (or the swipe's first): a step that changed nothing fails in about 6 s
        by, px = wait_change(host.BACK_FIRST_S)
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
    if not by and missing[0]:
        raise host.Fail(
            "timeout",
            f"cannot say whether the app went back: {missing[0]}; the back input had been sent: check the screen before "
            "you repeat it",
            screen_changed=seen_px[0] >= host.BACK_CHANGE_SHARE,
            truncated=True,
            **(out | {"navigated": None}),
        )
    if not by and blank[0] and seen_px[0] >= host.BACK_CHANGE_SHARE:
        raise host.Fail(
            "timeout",
            "cannot say whether the app went back: the screen changed, but it had no title, label or list to read, before or after; "
            "the back input had been sent: check the screen before you repeat it",
            screen_changed=True,
            next=host.ERR.see_screen("see which page it is before you go back again"),
            **(out | {"navigated": None}),
        )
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
            next=host.ERR.Step("look", hint="what is on this screen"),
            **out,
        )
    if not by:
        raise host.Fail(
            "timeout",
            f"the screen did not change in {out['back_s']} s after one back step (a tap on "
            f"{repr(target['label']) if target.get('label') else 'the back control'}, then one on the status bar); "
            "the back input had been sent: check the screen before you repeat it",
            screen_changed=False,
            **out,
        )
    return out
