"""Declaration and handler for frostline tap."""

from dataclasses import replace
from enum import Enum

import frostline_look as look

from .host import Host
from .interactive_specs import TapArgs as TapArgs
from .schema import Result


class Target(Enum):
    TEXT = "text"
    LOCATOR = "locate"
    POINT = "point"


def plan(args: TapArgs) -> Target:
    if args.text is not None:
        if args.locate is not None:
            raise ValueError("tap takes --text or --locate")
        return Target.TEXT
    if args.locate is not None:
        if args.x is not None or args.y is not None:
            raise ValueError("tap takes X Y, or REF, or --locate QUERY (not both)")
        return Target.LOCATOR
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
    if target is Target.TEXT:
        return host.cmd_tap_text(args)
    if target is Target.LOCATOR:
        return tap_locator(args, host)
    return tap_point(args, host)


def tap_locator(args: TapArgs, host: Host) -> Result:
    session = host.live_session()
    located, rows = host._locate_on_screen(session, args.locate, target="interactive")
    if not located["resolved"]:
        candidates = located["candidates"]
        score = candidates[0]["score"] if candidates else 0.0
        raise host.Fail(
            "ambiguous",
            f"locate {args.locate!r} is ambiguous (best score {score:.2f}, need >= 0.8 and lead >= 0.2): acted on nothing",
            query=args.locate,
            resolved=False,
            ambiguous=True,
            candidates=candidates,
            gen=located.get("gen"),
            rows=[look.public_row(row) for row in rows[:60]],
            next=f"pick one of the candidate refs above, e.g. frostline tap @e1~s{located.get('gen') or 1}",
        )
    hit = located["match"]
    result = run(replace(args, x=hit["ref"], locate=None), host)
    return dict(result, ref=hit["ref"], label=hit.get("label"), located=hit)


def tap_point(args: TapArgs, host: Host) -> Result:
    session = host.live_session()
    size = host.screen_size(session)
    x, y, target = host.action_point(session, args, "tap")
    orientation = host.scene_orientation(session)
    width, height = host.interface_size(orientation, size=size)
    host.point_check(width, height, (x, y))
    dx, dy = host.to_display(orientation, x, y, size=size)
    control = None
    control_eligible = (
        0 <= args.hold <= 10_000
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
                args.hold,
                control_eligible,
                host.session_time_scale(session),
            ),
        )
    if control_eligible:
        if shadow is not None:
            shadow.call("sent", shadow.sent)
        control = host._control_socket_call(
            session, "tap", x=dx, y=dy, hold_ms=args.hold
        )
    if control is None:
        if shadow is not None:
            shadow.call("sent", shadow.sent)
        number, reply = host.send_plan(session, host.plan_tap(dx, dy, args.hold))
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
    return dict(
        ok=state in ("done", "queued"),
        x=x,
        y=y,
        plan=number,
        injector=state,
        **target,
        **({"orientation": orientation} if orientation != 1 else {}),
    )
