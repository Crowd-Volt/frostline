"""Declaration and handler for frostline tap."""

from dataclasses import dataclass, replace
from enum import Enum

import frostline_look as look

from .host import Host
from .schema import CodeMode, Command, Converter, Result, Route, flag


@dataclass(frozen=True, slots=True)
class TapArgs:
    x: float | str | None = flag(None, "x", nargs="?", convert=Converter.COORD_OR_REF)
    y: float | None = flag(None, "y", nargs="?", convert=float)
    hold: int = flag(80, "--hold", convert=int)
    text: str | None = flag(
        None,
        "--text",
        help="tap this visible text: a ui-tree label first, else OCR of the current frame (lab 4 L4-0109)",
    )
    locate: str | None = flag(
        None,
        "--locate",
        metavar="QUERY",
        help='deterministic locator query (e.g. "the past tab"); acts only when best >= 0.8 and leads by >= 0.2',
    )
    contains: bool = flag(
        False,
        "--contains",
        action="store_true",
        help="with --text: the text may be part of a longer label or line",
    )
    nth: int | None = flag(
        None,
        "--nth",
        help="with --text: which match when several places show it (0 = top-left first)",
        convert=int,
    )
    wait: float | str = flag(
        0,
        "--wait",
        help="with --text: keep looking up to S app seconds (wall:S = host seconds)",
        convert=Converter.DURATION,
    )
    ocr_only: bool = flag(
        False,
        "--ocr-only",
        action="store_true",
        help="with --text: skip the ui-tree, read the frame only",
    )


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


COMMAND = Command[TapArgs, Host, Result](
    name="tap",
    args_type=TapArgs,
    handler=run,
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE, Route.CODE_MODE)),
    examples=(
        "frostline tap 200 400",
        "frostline tap 200 400 --hold 600   (long press)",
        'frostline tap --text "Continue"   (a ui-tree label, else OCR of the frame; L4-0109)',
        "frostline tap @e2~s1   (a ref from look --only or the last action; fails closed when stale)",
    ),
    code_mode=CodeMode(
        args=(
            (("x", "number"), ("y", "number"), ("hold_ms?", "number")),
            (("ref", "string"), ("hold_ms?", "number")),
            (
                ("label", "string"),
                ("contains?", "boolean"),
                ("index?", "number"),
                ("wait?", "number"),
                ("hold_ms?", "number"),
            ),
        ),
        reply="FrostlineResult",
        doc='Tap an element by its exact accessibility label (contains: true matches a substring, index picks the Nth match, wait is seconds to wait for it to appear), by ref from d.look({only: "all"}), or at x, y in points. hold_ms makes a long press. Short forms: d.tap("Save"), d.tap(120, 300).',
    ),
    manifest_routes={
        "tap": {
            "cli": ["tap"],
            "scope": "drive",
            "pos": ["C", "N"],
            "flags": {
                "--hold": "N",
                "--text": "T",
                "--contains": "F",
                "--nth": "N",
                "--wait": "N",
                "--ocr-only": "F",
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
                "--locate": "T",
            },
        },
        "tap-text": {
            "cli": ["tap", "--ocr-only"],
            "scope": "drive",
            "pos": [],
            "flags": {
                "--hold": "N",
                "--text": "T",
                "--contains": "F",
                "--nth": "N",
                "--wait": "N",
                "--ocr-only": "F",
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
            "required_flags": ["--text"],
        },
    },
    manifest_verbs={
        "tap": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.RENDER.tap.r_point",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 60,
            },
            "kit": [
                "frostline.py",
                "frostline_adapters/__init__.py",
                "frostline_adapters/shadow_sink.py",
                "frostline_adapters/tap_shadow.py",
                "frostline_commands/host.py",
                "frostline_commands/schema.py",
                "frostline_commands/tap.py",
                "frostline_core.py",
                "frostline_domain/__init__.py",
                "frostline_domain/budget.py",
                "frostline_domain/lifecycle.py",
                "frostline_domain/machine.py",
                "frostline_domain/model.py",
                "frostline_domain/settle.py",
                "frostline_domain/tap.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_look.py",
                "frostline_parser.py",
                "frostline_tapjudge.py",
            ],
            "policy": ["tap", "free"],
            "skill": True,
            "cli_only": "Use code mode for typed device operations.",
        }
    },
)
