"""Plan a coordinate tap using the same geometry as the legacy route."""

from frostline_domain.lifecycle import Vacant
from frostline_domain.model import (
    CommandError,
    DeviceMode,
    Expectation,
    Geometry,
    InputPlan,
    Orientation,
    Point,
    Route,
    SessionPhase,
    Snapshot,
    Space,
    TapArgs,
    WaitMode,
)

CONTROL_MAX_HOLD_MS = 10_000


def plan_tap(
    args: TapArgs,
    snapshot: Snapshot | Vacant,
    geometry: Geometry,
    mode: DeviceMode = DeviceMode.CONTROL,
) -> InputPlan | CommandError:
    if isinstance(snapshot, Vacant) or snapshot.phase not in (
        SessionPhase.CLAIMED,
        SessionPhase.BOOTING,
        SessionPhase.READY,
    ):
        return CommandError(
            "stale-session", "plan", "none", "no live session generation"
        )
    if snapshot.phase is not SessionPhase.READY:
        return CommandError("busy", "plan", "none", "session is starting")
    if args.expectation is not Expectation.NONE and mode is DeviceMode.FRAME_STEP:
        return CommandError(
            "usage", "plan", "none", "expectation requires a live clock"
        )

    width, height = geometry.width, geometry.height
    orientation = (
        geometry.orientation
        if args.point.space is Space.INTERFACE
        else Orientation.PORTRAIT
    )
    x, y = args.point.x, args.point.y
    bound_width, bound_height = geometry.bounds(args.point.space)
    if not (0 <= x < bound_width and 0 <= y < bound_height):
        return CommandError("usage", "plan", "none", "point is outside the screen")

    match orientation:
        case Orientation.LANDSCAPE_RIGHT:
            x, y = width - y, x
        case Orientation.LANDSCAPE_LEFT:
            x, y = y, height - x
        case Orientation.UPSIDE_DOWN:
            x, y = width - x, height - y
        case Orientation.PORTRAIT:
            pass

    return InputPlan(
        snapshot.session_key,
        snapshot.app_epoch,
        Point(x, y, Space.DISPLAY),
        args.hold,
        Route.CONTROL
        if mode is DeviceMode.CONTROL and args.hold <= CONTROL_MAX_HOLD_MS
        else Route.MAILBOX,
        WaitMode.IMMEDIATE if mode is DeviceMode.FRAME_STEP else args.wait,
        args.expectation,
    )
