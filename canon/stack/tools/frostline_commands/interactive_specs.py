"""Command declarations for observation and tap."""

from dataclasses import dataclass

from .defaults import DEFAULT_LABEL_LIMIT, SCROLL_MAX_PAGES
from .host import Host
from .schema import (
    Command,
    Converter,
    LazyHandler,
    Result,
    Route,
    Visibility,
    flag,
)


@dataclass(frozen=True, slots=True)
class LookArgs:
    image: bool = flag(
        False,
        "--image",
        action="store_true",
        help="include the image inline in JSON (the presented 1x frame; --scale native: 3x)",
    )
    now: bool = flag(
        False,
        "--now",
        action="store_true",
        help="read the screen as it is now: do not wait for the last input's screen to settle (a live view's read; the reply's frame says which presentation it is, seq, and how long ago the screen changed, presented_ms_ago)",
    )
    out: str | None = flag(
        None,
        "--out",
        metavar="PATH",
        help="save the screen as a PNG here and read nothing else (a pixels-only read: implies --image and --labels 0); - writes the PNG to stdout. "
        "At --scale native the PNG is rendered at the scale the app sees (3x: 1206x2622, Apple's @3x screenshot size), about 0.1-0.5 s",
    )
    scale: str | None = flag(
        None,
        "--scale",
        choices=("1", "native"),
        help="the image's scale: 1 (the presented 402x874 frame, default) or native (the app's own, 3x; with --image or --out)",
    )
    diff: bool = flag(
        False,
        "--diff",
        action="store_true",
        help="also say which labels were added and removed since the previous look of this session",
    )
    zoom: str | None = flag(
        None,
        "--zoom",
        metavar="LABEL|ID|x,y,w,h",
        help="include one small native 3x crop inline in JSON",
    )
    labels: int = flag(
        DEFAULT_LABEL_LIMIT,
        "--labels",
        metavar="N",
        help="label limit (default %(default)s, prioritizes controls; 0 skips the tree read)",
        convert=int,
    )
    all_labels: bool = flag(
        False,
        "--all-labels",
        action="store_true",
        help="lift the limit of 50 labels: list every label the default look keeps (covered views, keyboard keys, identifier-only text and repeats stay left out and are named in labels_note; add --raw to list those too)",
    )
    raw: bool = flag(
        False,
        "--raw",
        action="store_true",
        help="the accessibility tree itself instead of the labels: every view with its class, frame and hit-test, every element of a long list or table, unbanded (still bounded: lists over 4000 elements are not read, a slow container is cut, and one read stops after 1.5 s; a long table costs about 1 s of the app's main thread). The default look lists what a person sees once; the limit of 50 labels applies there (--all-labels lifts it)",
    )
    only: str | None = flag(
        None,
        "--only",
        choices=("buttons", "fields", "text", "all"),
        help='short rows instead of labels: generation-pinned ref (@e1~s1), label, role and tap centre of the buttons, fields or text on the screen; an unlabeled control gets a ref and a description. Then `tap @e2~s1`, `type @e3~s1 "text"` (an old ref fails closed with the current rows)',
    )
    broker_frame: bool = flag(
        False, "--broker-frame", action="store_true", visibility=Visibility.HIDDEN
    )
    remember_frame: bool = flag(
        False, "--remember-frame", action="store_true", visibility=Visibility.HIDDEN
    )
    inline_png: bool = flag(
        False, "--inline-png", action="store_true", visibility=Visibility.HIDDEN
    )


LOOK = Command[LookArgs, Host, Result](
    name="look",
    args_type=LookArgs,
    handler=LazyHandler("observation", "core_only"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="read labels, roles, frames and the screen verdict. Request an image or detail crop",
    examples=(
        "frostline look --json",
        "frostline look --image --json",
        'frostline look --zoom "Continue" --json',
        "frostline look --out evidence.png --scale native",
        "frostline look --raw --json   (every node with its class and frame)",
    ),
)


@dataclass(frozen=True, slots=True)
class TapArgs:
    x: float | str | None = flag(
        None,
        "x",
        nargs="?",
        metavar="TARGET",
        help="the label to tap, a ref (@e2~s1), or the point's X",
        convert=Converter.TARGET,
    )
    y: float | None = flag(None, "y", nargs="?", convert=float, help="the point's Y")
    hold_ms: int | None = flag(
        None,
        "--hold-ms",
        help="press length in ms of app time (default 40: two frames and more)",
        convert=int,
    )
    count: int = flag(
        1,
        "--count",
        help="2: a double tap, both taps in one gesture so UIKit sees them as one",
        choices=(1, 2),
        convert=int,
    )
    text: str | None = flag(
        None,
        "--text",
        help="tap this visible text: a ui-tree label first, else OCR of the current frame (a label that reads as a number goes here)",
    )
    contains: bool = flag(
        False,
        "--contains",
        action="store_true",
        help="with a label or --text: it may be part of a longer label or line",
    )
    index: int | None = flag(
        None,
        "--index",
        help="with a label or --text: which match when several places show it (0 = the first)",
        convert=int,
    )
    wait: float | str = flag(
        0,
        "--wait",
        help="with a label or --text: keep looking up to SECONDS app seconds (wall:SECONDS = host seconds)",
        convert=Converter.DURATION,
    )
    scroll: int = flag(
        0,
        "--scroll",
        metavar="N",
        help=f"with a label: when no match is on screen, scroll up to N pages (at most {SCROLL_MAX_PAGES}) and look again after each. A default read lists only the visible part of a long list. The largest visible scroll view moves, the way its own content offset says; the search ends at the end of that view's content or when a page does not move it. The view stays where the search stops, found or not; the result's scroll says where (pages, stopped, offset). Default 0: look at the screen as it is",
        convert=int,
    )
    settle: bool = flag(
        False,
        "--settle",
        action="store_true",
        help="wait in the call for the screen to settle and answer with the effect; without it the call answers at the first effect and the next look or action on the device waits for the settle",
    )
    frames: int | None = flag(
        None,
        "--frames",
        metavar="N",
        help="film what the tap sets off: one picture with N of the frames (2 to 24), in order, each with its time. The app is stepped frame by frame until the screen stands still (2 s at most), so none is missed on a busy machine; it takes 5 to 20 s. Needs --out",
        convert=int,
    )
    out: str | None = flag(
        None,
        "--out",
        metavar="FILE",
        help="with --frames: save the picture here (PNG)",
    )
    set: list[str] | None = flag(
        None,
        "--set",
        action="append",
        metavar="VALUE",
        help="bring the slider, switch, stepper or picker that the label names to this value, with real touches, and read it back; of a picker with several wheels once for each, from the left (- leaves one as it is)",
    )


TAP = Command[TapArgs, Host, Result](
    name="tap",
    args_type=TapArgs,
    handler=LazyHandler("tap", "run"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    examples=(
        'frostline tap "Settings"   (the element with that label)',
        'frostline tap "Sign" --contains --wait 5',
        "frostline tap 200 400",
        "frostline tap 200 400 --hold-ms 600   (long press)",
        'frostline tap "Open" --frames 8 --out open.png   (one picture with 8 frames of what happens next)',
        'frostline tap "Volume" --set 80%   (a slider, switch, stepper or picker)',
        'frostline tap --text "Continue"   (a ui-tree label first, else OCR of the frame)',
        "frostline tap @e2~s1   (a ref from look --only or the last action; fails closed when stale)",
    ),
)


@dataclass(frozen=True, slots=True)
class ShotArgs:
    name: str | None = flag(None, "name")


SHOT = Command[ShotArgs, Host, Result | None](
    name="_shot",
    args_type=ShotArgs,
    handler=LazyHandler("observation", "shot"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
)


@dataclass(frozen=True, slots=True)
class BlobArgs:
    action: str | None = flag(
        None, "action"
    )  # stat | put | get | need | assemble; frostline-core's handler checks it
    sha: str | None = flag(None, "sha")
    size: int | None = flag(None, "--size", convert=int)
    offset: int | None = flag(None, "--offset", convert=int)


# The member blob store (design W2-serve §2): served natively by frostline-core (impl go, cmd/frostline-core
# blob_handler.go). serve runs it as the member for remote uploads; the Python CLI never executes it.
BLOB = Command[BlobArgs, Host, Result | None](
    name="_blob",
    args_type=BlobArgs,
    handler=LazyHandler("observation", "blob"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
)


@dataclass(frozen=True, slots=True)
class SessionArgs:
    action: str | None = flag(
        None, "action"
    )  # get | put | merge | list | boot-put | boot-get; frostline-core's handler checks it
    device: str | None = flag(
        None, "device", nargs="?"
    )  # a device name, @solo, or (boot-*) a run id
    doc: str | None = flag(None, "--doc")  # JSON text
    fields: str | None = flag(None, "--fields")  # JSON list (merge)
    expect: str | None = flag(None, "--expect")  # JSON object (merge)


# The session authority (W2-lifecycle design 2.1): the device session record and the run's boot record live in the core's
# SQLite store, served natively by frostline-core (cmd/frostline-core session_store.go). The service account and root (and a
# frostline-admin running a CLI tree directly) may call it; the Python CLI reaches it through frostline_sessions and never
# executes it.
SESSION = Command[SessionArgs, Host, Result | None](
    name="_session",
    args_type=SessionArgs,
    handler=LazyHandler("observation", "session"),
    routes=frozenset((Route.LOCAL,)),
)


@dataclass(frozen=True, slots=True)
class EnrollArgs:
    action: str | None = flag(
        None, "action"
    )  # mint | check | redeem | revoke | manifest; frostline-core's handler checks it
    value: str | None = flag(
        None, "value"
    )  # mint: the member's account name; check, redeem: the invite code


# One-time invites for a member's own serve (design W2-serve §4): served natively by frostline-core (cmd/frostline-core
# enroll_handler.go). An admin mints a code for a member; the member's serve redeems it as that member. The Python CLI never
# executes it.
ENROLL = Command[EnrollArgs, Host, Result | None](
    name="_enroll",
    args_type=EnrollArgs,
    handler=LazyHandler("observation", "enroll"),
    routes=frozenset((Route.LOCAL, Route.MEMBER)),
)


@dataclass(frozen=True, slots=True)
class ClaimArgs:
    session: str | None = flag(
        None, "session", help="your agent session's id: its own device is a-ID"
    )  # frostline-core's handler checks it


# An agent claims its own fresh session device (a-ID) before its first `up` (`device claim ID`), so the box arms its forwards for it. Served natively by
# frostline-core (service/verbs/lifecycle claim.go); the Python CLI never executes it.
CLAIM = Command[ClaimArgs, Host, Result | None](
    name="device claim",
    examples=("frostline device claim 9f48225f",),
    args_type=ClaimArgs,
    handler=LazyHandler("host_reads", "served_by_core"),
    routes=frozenset((Route.LOCAL, Route.MEMBER)),
)


@dataclass(frozen=True, slots=True)
class PsArgs:
    """This command has no command-specific options."""


# The core's own process query (the verb `ps` was): devices with their processes, and the processes no live session owns. The Python
# runtime asks it after a device stops (frostline_sessions.scan, live); `device list` carries the devices of it and `doctor` names the
# leftovers. Served natively by frostline-core (service/verbs/lifecycle ps.go); no person types it.
PS = Command[PsArgs, Host, Result | None](
    name="_ps",
    args_type=PsArgs,
    handler=LazyHandler("host_reads", "served_by_core"),
    routes=frozenset((Route.LOCAL, Route.MEMBER)),
)


@dataclass(frozen=True, slots=True)
class AdmitArgs:
    bundle: str | None = flag(None, "--bundle")
    build: str | None = flag(None, "--build")
    for_device: str | None = flag(None, "--for")
    hold: bool = flag(False, "--hold", action="store_true")
    uncached: bool = flag(False, "--uncached", action="store_true")


# DESIGN-density-6-admission: may one more device start now (the box's load, the device priced by its app). `up` asks it
# (frostline_core._admit); served natively by frostline-core (service/verbs/lifecycle admit.go); no person types it.
ADMIT = Command[AdmitArgs, Host, Result | None](
    name="_admit",
    args_type=AdmitArgs,
    handler=LazyHandler("host_reads", "served_by_core"),
    routes=frozenset((Route.LOCAL, Route.MEMBER)),
)


@dataclass(frozen=True, slots=True)
class LiveArgs:
    pass


# A held session for a viewer: every presented frame on stdout, touches from stdin (service/verbs/input/live.go).
LIVE = Command[LiveArgs, Host, Result | None](
    name="live",
    args_type=LiveArgs,
    handler=LazyHandler("host_reads", "served_by_core"),
    routes=frozenset((Route.LOCAL, Route.MEMBER)),
    summary="a live session: each presented frame (JPEG) on stdout, touches as JSON lines on stdin, sent at once",
    examples=("frostline live < touches.jsonl > frames.bin",),
)


@dataclass(frozen=True, slots=True)
class SceneArgs:
    form: int = flag(
        1,
        "--form",
        help="2: also the messages that only form 2 of the stream has, each before the images it names",
        choices=(1, 2),
        convert=int,
    )


# A held session for a scene viewer: the device's scene as checked FLS1 records on stdout (service/verbs/input/scene.go).
SCENE = Command[SceneArgs, Host, Result | None](
    name="scene",
    args_type=SceneArgs,
    handler=LazyHandler("host_reads", "served_by_core"),
    routes=frozenset((Route.LOCAL, Route.MEMBER)),
    summary="a scene session: the device's Core Animation scene as checked FLS1 records and its images on stdout, until stdin ends",
    examples=("frostline --device NAME scene > scene.records",),
)


@dataclass(frozen=True, slots=True)
class EvidenceArgs:
    name: str | None = flag(None, "name")


EVIDENCE = Command[EvidenceArgs, Host, Result | None](
    name="_evidence",
    args_type=EvidenceArgs,
    handler=LazyHandler("observation", "evidence"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
)


COMMANDS = {
    command.name: command
    for command in (
        LOOK,
        TAP,
        SHOT,
        BLOB,
        SESSION,
        EVIDENCE,
        PS,
        ADMIT,
        LIVE,
        SCENE,
    )
}
