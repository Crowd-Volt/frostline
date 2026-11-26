"""Declaration and handler for frostline tap."""

from enum import Enum
from typing import Any

from .host import Host
from .interactive_specs import TapArgs as TapArgs
from .schema import Result

TAP_HOLD_MS = 80
DOUBLE_HOLD_MS, DOUBLE_GAP_MS = 40, 90
# the control socket presses for up to this long; a longer one is one finger's path with keep-alive frames
CONTROL_HOLD_MAX_MS = 10_000


class Target(Enum):
    TEXT = "text"
    POINT = "point"


def plan(args: TapArgs) -> Target:
    if args.text is not None:
        return Target.TEXT
    if (isinstance(args.x, str) and args.y is not None) or (
        not isinstance(args.x, str) and (args.x is None or args.y is None)
    ):
        raise ValueError("tap takes X Y or REF")
    return Target.POINT


def run(args: TapArgs, host: Host) -> Result:
    try:
        target = plan(args)
    except ValueError as error:
        raise host.Fail("usage", str(error)) from error
    count, gap = getattr(args, "count", 1), getattr(args, "gap", None)
    if count == 2 and target is Target.TEXT:
        raise host.Fail("usage", "tap --count 2 takes X Y or REF, not --text")
    if gap is not None and count != 2:
        raise host.Fail("usage", "--gap goes with --count 2")
    if target is Target.TEXT:
        return host.cmd_tap_text(args)
    return tap_point(args, host)


def tap_point(args: TapArgs, host: Host) -> Result:
    hold = args.hold
    if hold is None:
        hold = DOUBLE_HOLD_MS if args.count == 2 else TAP_HOLD_MS
    session = host.live_session()
    size = host.screen_size(session)
    x, y, target = host.action_point(session, args, "tap")
    orientation = host.scene_orientation(session)
    width, height = host.interface_size(orientation, size=size)
    host.point_check(width, height, (x, y))
    dx, dy = host.to_display(orientation, x, y, size=size)
    where = dict(
        x=x,
        y=y,
        **target,
        **({"orientation": orientation} if orientation != 1 else {}),
    )
    if args.count == 2:
        return double_tap(args, host, session, (dx, dy), where, hold)
    control = None
    control_eligible = (
        0 <= hold <= CONTROL_HOLD_MAX_MS
        # frame-step: while a take holds the clock the plan is queued for its next step (send_plan), never the socket's 10 s wait
        and not host.FRAME.frame_step_hold(host._frame_cli(), session)
    )
    shadow = host.tap_shadow
    if shadow is not None:
        shadow.call(
            "plan",
            lambda: shadow.plan(
                session,
                (x, y),
                (dx, dy),
                size,
                orientation,
                hold,
                control_eligible,
                host.session_time_scale(session),
            ),
        )
    if control_eligible:
        if shadow is not None:
            shadow.call("sent", shadow.sent)
        control = host._control_socket_call(session, "tap", x=dx, y=dy, hold_ms=hold)
    if control is None:
        if shadow is not None:
            shadow.call("sent", shadow.sent)
        if hold > CONTROL_HOLD_MAX_MS:
            number, reply = long_press(host, session, (dx, dy), size, hold)
        else:
            number, reply = host.send_plan(session, host.plan_tap(dx, dy, hold))
        state = reply.get("status")
    else:
        number, state = control["plan"], control["injector"]
    if shadow is not None:
        shadow.call(
            "receipt",
            shadow.receipt,
            number,
            state,
            "mailbox" if control is None else "control",
        )
    return dict(where, ok=state in ("done", "queued"), plan=number, injector=state)


def long_press(
    host: Host,
    session: dict[str, Any],
    point: tuple[float, float],
    size: tuple[int, int],
    hold: int,
) -> tuple[int, dict]:
    """One finger held in place, as a plan with keep-alive frames; the wait covers the whole hold."""
    path = [(0.0, *point), (float(hold), *point)]
    pressed, _ = host.plan_multitouch_fit([path], 16, size=size)
    wall_s = hold / 1000.0 * host.session_time_scale(session)
    return host.send_plan(session, pressed, timeout=10 + wall_s)


def double_tap(
    args: TapArgs,
    host: Host,
    session: dict[str, Any],
    point: tuple[float, float],
    where: dict,
    hold: int,
) -> Result:
    """lab 2 P111: two taps in one injector plan (down, up, gap, down, up), so UIKit sees a double tap."""
    gap = DOUBLE_GAP_MS if args.gap is None else args.gap
    dx, dy = point
    taps = [
        host.step(host.STEP_DOWN, dx, dy, hold),
        host.step(host.STEP_UP, dx, dy, gap),
        host.step(host.STEP_DOWN, dx, dy, hold),
        host.step(host.STEP_UP, dx, dy, 0),
    ]
    number, reply = host.send_plan(session, taps)
    return dict(
        where,
        ok=host.FRAME.plan_done(reply),
        count=2,
        plan=number,
        injector=reply.get("status"),
    )
