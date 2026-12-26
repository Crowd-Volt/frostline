"""CLI flags, help, and catalog metadata shared by parser and generators."""

import argparse
from dataclasses import dataclass

import frostline_human as H

from .defaults import EXPECT_TIMEOUT_S as EXPECT_TIMEOUT_S
from .host import Host
from .interactive_specs import ADMIT as ADMIT
from .interactive_specs import BLOB as BLOB
from .interactive_specs import CLAIM as CLAIM
from .interactive_specs import ENROLL as ENROLL
from .interactive_specs import EVIDENCE as EVIDENCE
from .interactive_specs import LIVE as LIVE
from .interactive_specs import LOOK as LOOK
from .interactive_specs import PS as PS
from .interactive_specs import SCENE as SCENE
from .interactive_specs import SESSION as SESSION
from .interactive_specs import SHOT as SHOT
from .interactive_specs import TAP as TAP
from .interactive_specs import EvidenceArgs as EvidenceArgs
from .interactive_specs import LookArgs as LookArgs
from .interactive_specs import PsArgs as PsArgs
from .interactive_specs import ShotArgs as ShotArgs
from .interactive_specs import TapArgs as TapArgs
from .schema import (
    Command,
    Converter,
    LazyHandler,
    Result,
    Route,
    Visibility,
    flag,
)

# Capture


@dataclass(frozen=True, slots=True)
class RecordArgs:
    out: str | None = flag(
        None,
        "out",
        help="output directory (frames/, frames.json, timestamps.txt, frames.ffconcat, summary.json)",
    )
    seconds: float | str | None = flag(
        None,
        "--seconds",
        convert=Converter.DURATION,
        help="maximum app seconds (default up to 10 within the native raw budget; wall:SECONDS = host seconds; at most 1200 s on the host)",
    )
    background: bool = flag(
        False,
        "--background",
        action="store_true",
        help="return at once; end with frostline record --stop DIR",
    )
    stop: bool = flag(
        False,
        "--stop",
        action="store_true",
        help="end a --background recording in DIR and print its summary",
    )
    owner: str | None = flag(
        None,
        "--owner",
        metavar="PID:START",
        help="end the take when that process ends (a code-mode run passes its own; "
        "START is field 22 of /proc/PID/stat)",
    )
    status: bool = flag(
        False,
        "--status",
        action="store_true",
        help="print what the recording in DIR is doing (DIR/live.json: state, frames written, last present age)",
    )
    received: str | None = flag(
        None, "--received", metavar="INSTANCE", help=argparse.SUPPRESS
    )  # the front's own: the files of that take are written, the box may let go of it
    start_on_motion: bool = flag(
        False,
        "--start-on-motion",
        action="store_true",
        help="keep the still first frame, then start the --seconds clock at the first new presented frame",
    )
    min_frames: int = flag(
        1,
        "--min-frames",
        convert=int,
        metavar="K",
        help="fewer than K frames is the error `still` (exit 17), and so is a screen that never changed when K is 2 or "
        "more; the take is kept. The default 1 keeps a take of a still screen (summary still: true)",
    )
    quiet: bool = flag(
        False,
        "--quiet",
        action="store_true",
        help="no progress line on stderr every 2 s (DIR/live.json is still written)",
    )
    element: str | None = flag(
        None,
        "--element",
        group="source",
        help="follow one accessibility label, identifier or #layer ID and save the cropped take",
    )
    rect: str | None = flag(
        None,
        "--rect",
        group="source",
        help="save a fixed crop x,y,w,h in points throughout the take",
    )
    region: str | None = flag(
        None,
        "--region",
        help="x,y,w,h in points: count the frames whose pixels changed there (a game viewport)",
    )
    scale: str = flag(
        "native",
        "--scale",
        help="native (the framebuffer scale) | 1 | 2 | 3 (above native: --video upscales)",
    )
    video: bool = flag(
        False,
        "--video",
        action="store_true",
        help="also write video.mp4 (VFR H.264, each frame at its own ms; opens in QuickTime) with ffmpeg if present",
    )
    native: bool = flag(
        False,
        "--native",
        action="store_true",
        help="every presented frame is rendered again at the app's scale (3x on a 3x device; --scale 1|2|3 "
        "to choose); --raw is then BGRA. Costs about 40 to 60 ms of render per frame at 3x and about 27 ms at 2x (measured), "
        "so a moving screen is recorded at 10 to 15 frames a second at 3x",
    )
    max_mb: int | None = flag(
        None,
        "--max-mb",
        convert=int,
        help="a safety stop: the take ends when what it has written passes this (default: sized from the duration and frame rate, with 2 GB reserved on disk; native uses the device pacing rate and keeps a 4 GB cap when the duration is omitted; the raw frames the device writes count: 12.6 MB each at 3x). What a frame costs: "
        "the 402x874 screen is 1.4 MB raw at 1x, 5.6 MB at 2x, 12.6 MB at 3x (PNG files are about a third of that; --native "
        "writes every presented frame raw first). A screen that moves all the time presents 60 frames a second: 3x fills 4096 MB "
        "in about 5 app seconds, 40000 MB in 53. Native preflight budgets the raw writes. "
        "--fps reduces kept frames and video.",
    )
    fps: float | None = flag(
        None,
        "--fps",
        convert=float,
        metavar="N",
        help="keep at most N presented frames per APP second (one per 1000/N ms of app time, "
        "whatever the time scale): 15 fps for 95 s is 1425 frames. The rest are not written or encoded. With --native the device still writes every present raw, so --fps thins the video, not the raw file that --max-mb counts",
    )
    slowmo: int | None = flag(
        None,
        "--slowmo",
        convert=int,
        metavar="N",
        help="the session must run at --time-scale N; implies --strip and --layers",
    )
    strip: bool = flag(
        False,
        "--strip",
        action="store_true",
        help="also write DIR/strip.png, a contact sheet at fixed app-time steps",
    )
    strip_every: float | None = flag(
        None,
        "--strip-every",
        convert=float,
        metavar="MS",
        help="with --strip: one tile every MS of app time (default: 12 tiles)",
    )
    strip_count: int = flag(
        12, "--strip-count", convert=int, visibility=Visibility.HIDDEN
    )
    layers: bool = flag(
        False,
        "--layers",
        action="store_true",
        help="also keep every frame's layer values in DIR/motion: frostline record analyze DIR reads them",
    )


RECORD = Command[RecordArgs, Host, Result](
    name="record",
    args_type=RecordArgs,
    handler=LazyHandler("host_reads", "served_by_core"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    examples=(
        "frostline record /tmp/take --seconds 10   (every presented frame + its present time)",
        "frostline record /tmp/take --native --seconds 5 --video   (every frame at the app's scale: 3x by default)",
        "frostline record /tmp/take --background ... frostline record --stop /tmp/take",
        "frostline record /tmp/game --seconds 5 --region 0,120,402,600 --video",
    ),
)


CAPTURE_COMMANDS = (RECORD,)
QUEUE_HELP = "wait in line up to S seconds (default 600, at most 1800) and start then, instead of being refused busy or full at once: while a phone without a name has the whole machine (or this one has none and others run), while the box is at its CPU knee or start pace (an up without --queue waits 600 s there too), and on a team box whose device slots are full; members take turns, the reply says your place, and leaving (`frostline down`, or the up that waits ending) gives the place up. Put it after APP"  # up --queue (ARBITER.md "The queue")
STATE_HELP = "start at one state of an earlier flow run, RUN:STATE (STATE: a state the flow declares, or a step number): a paused copy of it is resumed, else the run's flow replays to it; the answer's reached says which, and how long it took"  # up --state: Go serves it (service/verbs/lifecycle/upstate.go); this is its grammar
PAUSED_HELP = "with --state: leave the device paused at the state, a copy a later up --state RUN:STATE resumes (in place of a replay)"
UNTIL_HELP = "run only the flow's top-level steps up to STATE (a takeScreenshot's name) or step N, then stop with the device there"  # test flow --until: the Go core cuts the flow (flowruns.go)


# Conditions


def _rect_arg(v: str) -> list[int]:
    """X,Y,W,H in interface points"""
    try:
        r = [int(float(x)) for x in str(v).split(",")]
    except ValueError:
        r = []
    if len(r) != 4 or r[2] <= 0 or r[3] <= 0:
        raise argparse.ArgumentTypeError(
            f"a rectangle is X,Y,W,H in points, e.g. 0,100,402,300 (got {v!r})"
        )
    return r


ALLOW_UNREAD = "with --gone: the label counts as gone although a part of the app was not read (it answered too slowly, one look had no time for it, or the screen has more than one read keeps); without this "


@dataclass(frozen=True, slots=True)
class WaitArgs:
    label: str | None = flag(
        None,
        "label",
        nargs="?",
        help="wait until a visible node has this label (or, with --gone, until none does); the answer carries its node",
    )
    gone: bool = flag(
        False,
        "--gone",
        action="store_true",
        help="with LABEL: wait until no visible node has the label",
    )
    allow_unread: bool = flag(
        False,
        "--allow-unread",
        action="store_true",
        help=ALLOW_UNREAD
        + "--gone waits on, and fails at the timeout, because the label may be in that part",
    )
    contains: bool = flag(
        False,
        "--contains",
        action="store_true",
        help="with LABEL: the label may be part of a longer one",
    )
    new: bool = flag(
        False,
        "--new",
        action="store_true",
        help="with LABEL: match only labels added since the last action, excluding typed text; "
        "fails when a part of the screen before that action was not read, because the label may be an old one "
        "(--allow-unread accepts that)",
    )
    still: bool = flag(
        False,
        "--still",
        action="store_true",
        help="wait until the screen stops changing (see --ms)",
    )
    ms: float | str = flag(
        1000,
        "--ms",
        convert=Converter.MILLISECONDS,
        help="with --still: the frame must stay the same this long, ms of app time (default 1000)",
    )
    whole: bool = flag(
        False,
        "--whole",
        action="store_true",
        help="with --still: require every pixel, including the status bar, to stay unchanged for MS (unless limited by a region or mask)",
    )
    or_after: float | str | None = flag(
        None,
        "--or-after",
        convert=Converter.DURATION,
        metavar="S",
        help="with --still: stop waiting after S app seconds and answer ok with still: false and what is moving (where, how "
        "much of the screen, which labels), instead of failing at --timeout",
    )
    region: tuple[list[int], ...] | None = flag(
        None,
        "--region",
        convert=_rect_arg,
        action="append",
        metavar="X,Y,W,H",
        help="with --still: watch only this rectangle, in points (repeatable; counted in screen tiles of about 67 x 64 points)",
    )
    ignore: tuple[list[int], ...] | None = flag(
        None,
        "--ignore",
        convert=_rect_arg,
        action="append",
        metavar="X,Y,W,H",
        help="with --still: do not watch this rectangle: a video, a map, a looping animation (repeatable)",
    )
    cond: tuple[str, ...] | None = flag(
        None,
        "--for",
        dest="cond",
        nargs="+",
        metavar="CONDITION",
        help="a host condition instead of the screen: first-ui | ready | device-gone | cache-ready | background-idle | quiet | run-done NAME | file PATH (background-idle: no background pass is working now. A load-order recording may still be due once no device was used for 5 minutes: the answer names it and its time in seen.recording_due). first-ui and ready end at once, as up does (launch-failed, exit 8), when the app of that start has ended or drew nothing in its time",
    )
    timeout: float | str | None = flag(
        None,
        "--timeout",
        convert=Converter.DURATION,
        help="seconds. LABEL: app time (default 10; 0 answers from the screen now), waited to its end also on a screen that stands still; --still: app time (default 15); "
        "--for: wall seconds (default 300), on timeout exit 5 and the last thing seen; wall:SECONDS = host seconds",
    )
    hold: float | None = flag(
        None,
        "--hold",
        convert=float,
        help="with --for quiet: the box must stay quiet this many seconds in a row (the timeout covers the hold)",
    )


WAIT = Command[WaitArgs, Host, Result](
    name="wait",
    args_type=WaitArgs,
    handler=LazyHandler("host_reads", "served_by_core"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="block until something is true: a label is on screen (or gone), the screen is still, or a host condition holds (--for)",
    examples=(
        'frostline wait "Done" --timeout 10',
        'frostline wait "Loading" --gone',
        'frostline wait "Settings" --timeout 0   (the node now, or not-found)',
        "frostline wait --still --ms 500",
        "frostline wait --for ready --timeout 120",
        "frostline wait --for device-gone",
        "frostline wait --for cache-ready --timeout 1800",
        "frostline wait --for quiet --hold 180 --timeout 1200",
        "frostline wait --for run-done agent-20261117T224057-961439950",
        "frostline wait --for file /var/tmp/out/done.json --timeout 600",
    ),
)


@dataclass(frozen=True, slots=True)
class ExpectArgs:
    visible: tuple[str, ...] | None = flag(
        None,
        "--visible",
        action="append",
        metavar="LABEL",
        help="this label is on screen (repeatable)",
    )
    gone: tuple[str, ...] | None = flag(
        None,
        "--gone",
        action="append",
        metavar="LABEL",
        help="this label is not on screen (repeatable)",
    )
    allow_unread: bool = flag(
        False,
        "--allow-unread",
        action="store_true",
        help=ALLOW_UNREAD
        + "--gone fails, because the label may be in that part. With --navigated: the two screens count as different although only that part may differ",
    )
    pixel: tuple[str, ...] | None = flag(
        None,
        "--pixel",
        action="append",
        metavar="COND",
        help="a colour test in display points, for screens without labels (a map, a game, a canvas): X,Y=RRGGBB = that "
        "point is that colour; X,Y,W,H=RRGGBB@P = at least P %% of the region is (default 50); ~T = per-channel "
        "tolerance (default 24); != = is not. Repeatable. Example: --pixel 0,300,402,300=ff3b30~40@1",
    )
    change: bool = flag(
        False,
        "--change",
        action="store_true",
        help="the screen changes (pixels) from now",
    )
    navigated: bool = flag(
        False,
        "--navigated",
        action="store_true",
        help="another screen than now: most visible labels are different",
    )
    contains: bool = flag(
        False, "--contains", action="store_true", help="labels match as substrings"
    )
    timeout: float | str | None = flag(
        None,
        "--timeout",
        convert=Converter.DURATION,
        help=f"app seconds (default {EXPECT_TIMEOUT_S:g}), waited to their end also on a screen that stands still; wall:SECONDS = host seconds",
    )
    step: str | None = flag(None, "--step", help="a name for this step in the failure")


EXPECT = Command[ExpectArgs, Host, Result](
    name="expect",
    args_type=ExpectArgs,
    handler=LazyHandler("observation", "core_only"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="stop a drive here unless the screen is what the next step assumes (exit 16, screenshot + tree)",
    examples=(
        'frostline expect --visible "24 events nearby" --timeout 30 --step feed-loaded',
        'frostline expect --gone "Loading" --timeout 20',
        "frostline tap 64 230 --expect-change --step open-result   (the same check on an action)",
    ),
)


CONDITIONS_COMMANDS = (
    WAIT,
    EXPECT,
)


# Flows


@dataclass(frozen=True, slots=True)
class RunArgs:
    action: str | None = flag(
        None,
        "action",
        nargs="?",
        help="show | list | - (script from stdin) | FILE.js | FILE.ts",
    )
    name: str = flag(
        "last", "name", nargs="?", help="show: last (default) or a run name"
    )
    lang: str | None = flag(
        None,
        "--lang",
        choices=("js", "ts"),
        help="script language (default: file extension or js)",
    )
    timeout: float = flag(
        300.0,
        "--timeout",
        convert=float,
        help="code mode: wall timeout in seconds (default 300, max 600)",
    )
    out_tokens: int = flag(
        3000,
        "--out-tokens",
        convert=int,
        help="code mode: result cap in tokens (default 3000, range 256 to 20000)",
    )
    wait: float = flag(
        0,
        "--wait",
        convert=float,
        help="code mode: queue up to this many seconds behind a script already running on this device (default 0: answer busy at once; scripts on other devices of your account run in parallel)",
    )
    limit: int = flag(
        20, "--limit", convert=int, help="list: at most this many (default 20)"
    )
    all: bool = flag(
        False,
        "--all",
        action="store_true",
        help="list: also the kit's own launches (warm-up and cache builds)",
    )


RUN = Command[RunArgs, Host, Result](
    name="run",
    args_type=RunArgs,
    handler=LazyHandler("flows", "run"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="run sandboxed JavaScript or TypeScript next to the device (`run FILE | -`), or inspect past runs (`run show|list`)",
    description="In a saved check, the app under test is already running: omit d.up and d.down. A check that has to begin on the first screen begins with d.relaunch(), or d.relaunch({clearState: true}) if the app keeps a login; without it, a second run goes on where the first one ended.",
    examples=(
        "frostline run show --json            the last run of this device",
        "frostline run list",
        "frostline run checks/look.ts",
        "frostline run - --timeout 600 --out-tokens 6000 < long-check.ts",
    ),
)


@dataclass(frozen=True, slots=True)
class ReadRunArgs:
    run: str | None = flag(None, "run")
    session: str | None = flag(None, "--session")


READ_RUN = Command[ReadRunArgs, Host, Result](
    name="_read-run",
    args_type=ReadRunArgs,
    handler=LazyHandler("flows", "read_run"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary=argparse.SUPPRESS,
    examples=(),
)


@dataclass(frozen=True, slots=True)
class FlowArgs:
    file: str | None = flag(
        None,
        "file",
        help="a scoreboard flow (.json steps; run by the scoreboard next to it, see docs/agent/SKILL.md), a Maestro subset flow (.yaml), or a folder of Maestro flows: a suite, chosen as Maestro chooses them (its config.yaml flows: globs and tags; see --devices)",
    )
    output: str | None = flag(
        None,
        "--output",
        help="directory for screenshots and report.json (default RUN/flows/<name>-<time>; .json: scoreboard/results/flows/<time>-flow-<name>)",
    )
    dry_run: bool = flag(
        False,
        "--dry-run",
        action="store_true",
        help="check the file against the supported subset only",
    )
    failure_as: str | None = flag(None, "--failure-as", visibility=Visibility.HIDDEN)
    flow_root: str | None = flag(None, "--flow-root", visibility=Visibility.HIDDEN)
    observe: bool = flag(
        False, "--observe", visibility=Visibility.HIDDEN, action="store_true"
    )
    strict: bool = flag(
        False,
        "--strict",
        action="store_true",
        help=".yaml: an input step (tapOn, swipe, inputText, pressKey, back...) that leaves the screen unchanged fails the flow at that step (no effect) instead of passing; optional steps are exempt",
    )
    app: str | None = flag(
        None,
        "--app",
        help="added app name or authorized .app path; a YAML flow needs it unless that app is already running (appId asserts identity)",
    )
    live: bool = flag(
        False,
        "--live",
        action="store_true",
        help=".json: run on the app that is up now (no up, no down)",
    )
    status_bar_time: str | None = flag(
        None,
        "--status-bar-time",
        convert=H.status_bar_time,
        metavar="H:MM",
        help=H.STATUS_BAR_TIME_HELP,
    )
    secrets: str | None = flag(
        None,
        "--secrets",
        help='.json: JSON {"FIXTURE.KEY": value} for the flow\'s secret steps ("-" = stdin); never printed',
    )
    no_fixtures: bool = flag(
        False,
        "--no-fixtures",
        action="store_true",
        help=".json: do not start the flow's fixtures (your own servers)",
    )
    variant: str | None = flag(
        None,
        "--variant",
        visibility=Visibility.ADVANCED,
        help="launch variant tokens; YAML applies these on cold launch and refuses changes to an active session",
    )
    env: tuple[str, ...] | None = flag(
        None,
        "-e",
        "--env",
        action="append",
        metavar="KEY=VALUE",
        help=".yaml: a ${KEY} value (Maestro -e); overrides the flow's env. Put secrets in --env-file instead (a command line is visible to other processes)",
    )
    env_file: tuple[str, ...] | None = flag(
        None,
        "--env-file",
        action="append",
        metavar="FILE",
        help=".yaml: KEY=VALUE lines from a mode-600 file of yours (secrets: never printed; redacted in the report)",
    )
    app_id: str | None = flag(
        None,
        "--app-id",
        help=".yaml: the flow's appId names this session's app (a dev build with another bundle id)",
    )
    devices: int | None = flag(
        None,
        "--devices",
        convert=int,
        metavar="N",
        help="a suite (FILE is a folder): run its flows on N of your devices (1-8, default 1), all brought up at once, each running flows as soon as it is up, in parallel, longest first; writes junit.xml, summary.json and summary.txt to --output. Exit 0 all passed, 11 a flow failed",
    )
    config: str | None = flag(
        None,
        "--config",
        metavar="FILE",
        help="a suite: the Maestro workspace config whose flows: globs and includeTags/excludeTags choose the flows (default FOLDER/config.yaml; without one, the folder's top-level flows)",
    )
    pin: tuple[str, ...] | None = flag(
        None,
        "--pin",
        action="append",
        metavar="GLOB",
        help="a suite: flows matching GLOB (a path in the folder) run on the first device to come up, one after another, after its other flows (flows that share fixture state); a pin orders flows the config chooses, and one that matches none of them is refused",
    )
    timings: str | None = flag(
        None,
        "--timings",
        metavar="FILE",
        help="a suite: a previous run's summary.json; its flow times put the longest flows first",
    )
    adopt_up: bool = flag(
        False,
        "--adopt-up",
        action="store_true",
        help="a suite: a device of yours that is already up and ready (this job started it during its build) is moved to the app's new build with relaunch --app, or taken down and up again, instead of being refused as busy. Pass it only in the job that started those devices",
    )
    until: str | None = flag(None, "--until", metavar="STATE", help=UNTIL_HELP)
    _member_app_snapshot: str | None = None


FLOW = Command[FlowArgs, Host, Result](
    name="flow",
    args_type=FlowArgs,
    handler=LazyHandler("flows", "flow"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="run a flow: a scoreboard flow (.json, the canonical format) or a Maestro subset (.yaml)",
    examples=(
        'frostline test flow flows/enteauth.json --app "Ente Auth"     its fixtures up, the app up, steps, down',
        "frostline test flow flows/enteauth.json --live            the app that is up now (no up/down)",
        'frostline test flow flows/x.json --app X --secrets s.json   values for {"secret": "FIXTURE.KEY"} steps (stdin: -)',
        "frostline test flow flows/x.json --dry-run                check the file only",
        "frostline test flow login.yaml                            a Maestro subset flow on the live session",
    ),
)


FLOWS_COMMANDS = (RUN, READ_RUN, FLOW)


# Host Reads


@dataclass(frozen=True, slots=True)
class AppsArgs:
    """This command has no command-specific options."""


APPS = Command[AppsArgs, Host, Result](
    name="app list",
    args_type=AppsArgs,
    handler=LazyHandler("host_reads", "served_by_core"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="list installed apps",
    examples=("frostline app list", "frostline app list --json"),
)


@dataclass(frozen=True, slots=True)
class VersionArgs:
    licence: bool = flag(
        False,
        "--licence",
        action="store_true",
        help="the source offer for the kit's GPL-licensed parts and where its licences are",
    )


VERSION = Command[VersionArgs, Host, Result](
    name="version",
    args_type=VersionArgs,
    handler=LazyHandler("host_reads", "served_by_core"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="the kit's release; --licence: where the source of its GPL-licensed parts is",
    examples=("frostline version --json", "frostline version --licence"),
)


@dataclass(frozen=True, slots=True)
class DevicesArgs:
    all: bool = flag(
        False,
        "--all",
        action="store_true",
        help="also ended and failed sessions and the runtime's own background device",
    )
    private: bool = flag(
        False,
        "--private",
        action="store_true",
        help="also the names, states and ages of private devices (up --private), which are only counted otherwise; their key shows the rest",
    )


DEVICES = Command[DevicesArgs, Host, Result](
    name="device list",
    args_type=DevicesArgs,
    handler=LazyHandler("host_reads", "served_by_core"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="the devices on this host: session, state, whose, how old, time left, CPU budget (lab 4 L4-0097); --all adds ended ones",
    examples=(
        "frostline device list --json",
        "frostline device list --all",
        "frostline --device NAME look   (what one of them shows)",
    ),
)


@dataclass(frozen=True, slots=True)
class DeviceTypesArgs:
    """This command has no command-specific options."""


DEVICE_TYPES = Command[DeviceTypesArgs, Host, Result](
    name="device types",
    args_type=DeviceTypesArgs,
    handler=LazyHandler("host_reads", "served_by_core"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="the supported device types and their screen sizes",
    examples=("frostline device types --json",),
)


@dataclass(frozen=True, slots=True)
class GcArgs:
    dry_run: bool = flag(
        False,
        "--dry-run",
        action="store_true",
        help="list what would go (the default without --yes)",
    )
    yes: bool = flag(
        False,
        "--yes",
        action="store_true",
        help="remove exactly the listed records (and the dead hidden stages of snapshot saves)",
    )
    snapshots: bool = flag(
        False,
        "--snapshots",
        action="store_true",
        help="with --yes: also remove the stale app-data snapshots listed under `snapshots` (members' saved logins; without this flag they are only listed)",
    )
    snapshot_days: float = flag(
        30.0,
        "--snapshot-days",
        metavar="DAYS",
        help="an app-data snapshot older than this is stale (default 30)",
        convert=float,
    )
    older_than: float = flag(
        72.0,
        "--older-than",
        metavar="HOURS",
        help="only records older than this (default 72; never under 0.25: a record that young may still be written)",
        convert=float,
    )
    keep: int = flag(
        20,
        "--keep",
        metavar="N",
        help="always keep the newest N of each kind (default 20)",
        convert=int,
    )
    free_to: float | None = flag(
        None,
        "--free-to",
        metavar="GB",
        help="until this many GB would be free, also take the shared cache of the kit before this one, then beyond the age rule the oldest of the remaining records (never the newest --keep of a folder, a record under 15 minutes old, a pinned or a live run); `records` in the result says what each folder holds",
        convert=float,
    )


GC = Command[GcArgs, Host, Result](
    name="gc",
    args_type=GcArgs,
    handler=LazyHandler("host_reads", "gc"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="what Frostline keeps on disk that can go (old run and launch records, copies of apps that no phone needs, shared caches no installed kit uses), how much it frees, what each record folder holds, free space against the floor; removes only with --yes, never a pinned or live run",
    examples=(
        "frostline gc --dry-run",
        "frostline gc --dry-run --older-than 24 --keep 5",
        "frostline gc --yes",
        "frostline gc --dry-run --free-to 60   (the oldest records first until 60 GB are free)",
        "touch RUN/PINNED   (keep a run for good; names also in STATE/gc-pins.json; FROSTLINE_GC_PIN pins for one gc)",
    ),
)


@dataclass(frozen=True, slots=True)
class DoctorArgs:
    """`doctor` checks this machine, or with --requires the named iOS capabilities."""

    requires: str | None = flag(
        None,
        "--requires",
        metavar="NAMES",
        help="check these iOS capabilities instead of the machine, comma-separated (push,storekit,keychain): each is supported, partial or unsupported, with why; exits 12 if one is unsupported",
    )


DOCTOR = Command[DoctorArgs, Host, Result](
    name="doctor",
    args_type=DoctorArgs,
    handler=LazyHandler("host_reads", "served_by_core"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    examples=(
        "frostline doctor            check this machine: the kit, the namespace service, systemd --user, CPUs, disk",
    ),
)


HOST_READS_COMMANDS = (APPS, VERSION, DEVICES, DEVICE_TYPES, PS, ADMIT, GC, DOCTOR)


# Input


CURVES = {"linear": "linear", "ease": "ease-in-out", "pan": "ease-out"}


@dataclass(frozen=True, slots=True)
class RotateArgs:
    orientation: str | None = flag(
        None,
        "orientation",
        help="portrait, landscape-left, landscape-right, upside-down, face-up, face-down, or 1..6",
    )


ROTATE = Command[RotateArgs, Host, Result](
    name="device rotate",
    args_type=RotateArgs,
    handler=LazyHandler("input", "core_only"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="turn the device; the app's interface follows if the app supports it (lab 2 C170)",
    examples=(
        "frostline device rotate landscape-left",
        "frostline device rotate portrait",
        "frostline device rotate 4   (UIDeviceOrientation)",
    ),
)


@dataclass(frozen=True, slots=True)
class SwipeArgs:
    x1: float | None = flag(None, "x1", convert=float, nargs="?", help="start x")
    y1: float | None = flag(None, "y1", convert=float, nargs="?", help="start y")
    x2: float | None = flag(None, "x2", convert=float, nargs="?", help="end x")
    y2: float | None = flag(None, "y2", convert=float, nargs="?", help="end y")
    ms: int | float | str = flag(
        300,
        "ms",
        nargs="?",
        convert=Converter.MILLISECONDS,
        help="duration: ms of APP time (default 300), or 4s, app:4s, wall:64s (host time on a --time-scale device); 16 ms to 60 s of app time",
    )
    curve: str | None = flag(
        None,
        "--curve",
        choices=tuple(sorted(CURVES)),
        help="linear (constant speed, the default) | ease (in and out) | pan (slows to a stop: no fling)",
    )
    hold_ms: int | None = flag(
        None,
        "--hold-ms",
        metavar="N",
        help="drag after a hold: keep the finger still at X1 Y1 this many ms of app time first, then move over the swipe's duration",
        convert=int,
    )
    after: str | None = flag(
        None,
        "--after",
        metavar="DUR",
        help="with --hold-ms: keep the finger at X2 Y2 this long before lifting",
    )
    fingers: int | None = flag(
        None,
        "--fingers",
        metavar="2|3",
        help="2 or 3 fingers side by side, 50 points apart across the travel (default: one finger)",
        convert=int,
    )
    toward: str | None = flag(
        None,
        "--toward",
        choices=("down", "left", "right", "up"),
        help="the way the finger goes, in place of the points: up, down, left or right through the middle of the screen, slowing to a stop, so that a list moves "
        "by most of a page",
    )
    settle: bool = flag(
        False,
        "--settle",
        action="store_true",
        help="wait in the call for the screen to settle and answer with the effect; without it the call answers at the first effect and the next look or action on the device waits for the settle",
    )


SWIPE = Command[SwipeArgs, Host, Result](
    name="swipe",
    args_type=SwipeArgs,
    handler=LazyHandler("input", "core_only"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    examples=(
        "frostline swipe 200 700 200 200   (scroll down)",
        "frostline swipe 105 165 186 110 500 --hold-ms 300 --after 15s   (hold, drag, then keep it there)",
        "frostline swipe 200 600 200 200 --fingers 2   (two fingers scroll)",
        "frostline swipe --toward up   (scroll down by most of a page)",
    ),
)


@dataclass(frozen=True, slots=True)
class TypeArgs:
    text: str | None = flag(None, "text", nargs="?", help="the text (or --secret)")
    text2: str | None = flag(None, "text2", nargs="?", visibility=Visibility.HIDDEN)
    via: str | None = flag(None, "--via", choices=("hid", "text"), help="keys or paste")
    verify: bool = flag(True, "--no-verify", action="store_false", help="no read-back")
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
    clear: bool = flag(
        False,
        "--clear",
        action="store_true",
        help="select all in the field and delete it first, so the text replaces what was there (type otherwise follows it)",
    )
    settle: bool = flag(
        False,
        "--settle",
        action="store_true",
        help="wait in the call for the screen to settle and answer with the effect; without it the call answers at the first effect and the next look or action on the device waits for the settle",
    )
    check: bool = flag(
        True,
        "--no-check",
        action="store_false",
        help="skip the accessibility-tree check that the field received the text (lab 4 L4-0137; every HID type since L4-0138)",
    )


TYPE = Command[TypeArgs, Host, Result](
    name="type",
    args_type=TypeArgs,
    handler=LazyHandler("input", "core_only"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    examples=(
        'frostline type "hello"',
        'frostline type "hello" --via hid',
        'frostline type "hello" --into "Message" --submit   (tap the field if it has no focus, type, press return)',
        'frostline type "new" --into "Name" --clear   (what was in the field is replaced)',
        'frostline type @e3~s1 "hello"   (@e3~s1 is a field ref from look --only or the last action)',
        "frostline type --secret --into Password --submit < password.txt",
        "frostline type --secret < password.txt   (from stdin; never echoed or logged)",
    ),
)


@dataclass(frozen=True, slots=True)
class KeyArgs:
    name: str | None = flag(
        None,
        "name",
        nargs="?",
        metavar="KEY",
        help="a key or a chord: return, space, escape, left/right/up/down, shift, ctrl, alt, cmd, f1-f12, home, end, pageup, pagedown, a-z, 0-9; chords join with + (ctrl+left); back goes back one screen (the navigation bar's back button, else the edge swipe); dismiss hides the software keyboard",
    )
    count: int = flag(1, "--count", convert=int, help="press it N times (default 1)")
    hold_ms: int | None = flag(
        None,
        "--hold-ms",
        metavar="N",
        help="keep the key (or chord) down this many ms of app time",
        convert=int,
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
    settle: bool = flag(
        False,
        "--settle",
        action="store_true",
        help="wait in the call for the screen to settle and answer with the effect; without it the call answers at the first effect and the next look or action on the device waits for the settle",
    )
    allow_occluded: bool = flag(
        False,
        "--allow-occluded",
        action="store_true",
        help='with back: when the app\'s hit test says every back control is covered (a false "occluded"), tap the first one anyway; a control a touch reaches is tapped as usual; the reply says what covered it',
    )


KEY = Command[KeyArgs, Host, Result](
    name="key",
    args_type=KeyArgs,
    handler=LazyHandler("input", "core_only"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    examples=(
        "frostline key return",
        "frostline key left --hold-ms 800",
        "frostline key back   (the navigation bar's back button, else the left-edge swipe)",
        "frostline key dismiss   (hide the keyboard; key return would submit)",
        "frostline key ctrl+left",
        "frostline key --down up   (stays down until: frostline key --up up | --up all)",
        "frostline key --timeline 'up@0-3000,left@1000-1800'   (accelerate, steer left for 0.8 s)",
    ),
)


@dataclass(frozen=True, slots=True)
class GestureArgs:
    kind: str | None = flag(
        None,
        "kind",
        choices=("pinch", "drag", "rotate", "multitouch"),
        help="pinch X Y SCALE [--ms N]: two fingers around (X, Y), scale > 1 zooms in, < 1 out; drag X1 Y1 X2 Y2 [--hold-ms N]: hold at X1 Y1, then drag to X2 Y2; rotate X Y DEGREES [--distance PT] [--ms N]: two fingers around (X, Y) turn, DEGREES > 0 clockwise; multitouch PATHS.json, - (stdin) or --plan-json JSON: up to 5 fingers from a list of [t_ms, x, y] or {t, x, y} samples",
    )
    values: tuple[str, ...] = flag(
        (),
        "values",
        nargs="*",
        help="the kind's coordinates (points), or the paths file of multitouch (- reads it from stdin)",
    )
    ms: int | float | str = flag(
        600,
        "--ms",
        convert=Converter.MILLISECONDS,
        help="pinch and rotate: duration in ms of app time (default 600), or 1.5s, wall:8s",
    )
    hold_ms: int | None = flag(
        None,
        "--hold-ms",
        metavar="N",
        help="drag: keep the finger still at X1 Y1 this many ms of app time before it moves (default 1000)",
        convert=int,
    )
    distance: float | None = flag(
        None,
        "--distance",
        metavar="PT",
        help="rotate: points between the two fingers (default 120)",
        convert=float,
    )
    plan_json: str | None = flag(
        None,
        "--plan-json",
        metavar="JSON",
        help='multitouch: the plan itself, {"fingers": [...], "frame_ms": N} or the list of fingers, at most 32 KiB (a larger plan: PATHS.json or -)',
    )
    settle: bool = flag(
        False,
        "--settle",
        action="store_true",
        help="wait in the call for the screen to settle and answer with the effect; without it the call answers at the first effect and the next look or action on the device waits for the settle",
    )


GESTURE = Command[GestureArgs, Host, Result](
    name="gesture",
    args_type=GestureArgs,
    handler=LazyHandler("input", "gesture"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="a two-finger pinch or rotation, a drag after a hold, or fingers from a plan",
    examples=(
        "frostline gesture pinch 201 437 1.5   (zoom in at the point)",
        "frostline gesture pinch 201 437 0.5 --ms 800",
        "frostline gesture drag 105 165 186 110 --hold-ms 800",
        "frostline gesture rotate 201 437 90   (two fingers turn a quarter turn clockwise)",
        "frostline gesture multitouch paths.json",
        "frostline gesture multitouch --plan-json '[[[0,150,400],[300,90,400]],[[0,250,400],[300,310,400]]]'",
    ),
)


INPUT_COMMANDS = (ROTATE, GESTURE, SWIPE, TYPE, KEY)


# Lifecycle


@dataclass(frozen=True, slots=True)
class AddArgs:
    source: str | None = flag(
        None,
        "source",
        help="MyApp.app, a .zip/.tar.gz holding one, an .ipa, or an .xcarchive (an arm64 iOS simulator build, or a device build not encrypted by the App Store)",
    )
    name: str | None = flag(
        None, "--name", help="the name to launch it by (default: the .app name)"
    )
    no_warm: bool = flag(
        False, "--no-warm", action="store_true", help="skip the warm-up launch"
    )
    own_localhost: bool = flag(
        False,
        "--own-localhost",
        action="store_true",
        help="for an app you do not trust: its first launch, and those that Frostline makes of it by itself, have a localhost of their own, as with frostline up --own-localhost",
    )
    replace: bool = flag(
        True, "--replace", visibility=Visibility.HIDDEN, action="store_true"
    )
    resources_only: bool = flag(
        False, "--resources-only", visibility=Visibility.HIDDEN, action="store_true"
    )
    keep: str | None = flag(
        None,
        "--keep",
        metavar="N",
        help="older copies of this app (same bundle id and kind of build, other names: a dev build that loads its JS is no copy of a build with its JS baked in) to keep for rollback, newest first: a number, or all (default 2; the rest are removed, but never one launched in the last 14 days). all also keeps your apps not launched for 14 days, which an add otherwise removes a week after app list, doctor or an add first showed them unused to you",
    )
    force: bool = flag(
        False,
        "--force",
        action="store_true",
        help="copy it again even when this build is already added unchanged",
    )
    check: bool = flag(
        False,
        "--check",
        action="store_true",
        help="add nothing: say whether this is the build that is added under its name (or --name): `same` true or false",
    )
    shared: bool = flag(
        False,
        "--shared",
        action="store_true",
        help="refused on a team box: every member adds their own apps",
    )
    source_sig: str | None = flag(None, "--source-sig", visibility=Visibility.HIDDEN)
    from_name: str | None = flag(None, "--from-name", visibility=Visibility.HIDDEN)


ADD = Command[AddArgs, Host, Result](
    name="app add",
    args_type=AddArgs,
    handler=LazyHandler("host_reads", "served_by_core"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="install a simulator build (once per build)",
    examples=(
        "frostline app add MyApp.app",
        "frostline app add ~/Downloads/MyApp.zip",
        "frostline app add build.tar.gz --name MyApp",
        "frostline app add MyApp.app --no-warm      skip the first launch (it does the app's one-time work)",
        "frostline app add MyApp.app --name my-r3 --keep all      keep every older copy of this bundle id (default: the 2 newest)",
    ),
)


@dataclass(frozen=True, slots=True)
class RemoveArgs:
    target: str | None = flag(
        None,
        "target",
        help="the added app (name, OWNER/NAME, display name or bundle id)",
    )
    force: bool = flag(
        False,
        "--force",
        visibility=Visibility.HIDDEN,
        action="store_true",
        help="multi-user box, an admin: remove another member's app",
    )


REMOVE = Command[RemoveArgs, Host, Result](
    name="app remove",
    args_type=RemoveArgs,
    handler=LazyHandler("host_reads", "served_by_core"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="remove an added app (its copy; its saved data stays: frostline state clear APP)",
    examples=(
        "frostline app remove MyApp",
        "frostline app remove alice/MyApp   (a build added as alice/MyApp)",
    ),
)


@dataclass(frozen=True, slots=True)
class PushFileArgs:
    app: str | None = flag(
        None, "app", help="the app (added name, bundle id or .app path)"
    )
    source: str | None = flag(
        None, "source", help="a file or folder (- = a tar on stdin)"
    )
    dest: str | None = flag(
        None,
        "dest",
        nargs="?",
        help="the name or relative path inside the place (end with / for a folder); default SOURCE's name",
    )
    to: str = flag(
        "documents",
        "--to",
        choices=["documents", "files", "home"],
        help="documents (default), files (On My iPhone) or home",
    )
    force: bool = flag(
        False,
        "--force",
        visibility=Visibility.HIDDEN,
        action="store_true",
        help="multi-user box, an admin: push into another member's app data on their device",
    )


PUSH_FILE = Command[PushFileArgs, Host, Result](
    name="state push",
    args_type=PushFileArgs,
    handler=LazyHandler("host_reads", "served_by_core"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="put a file or folder into an app's home on this device (its Documents by default)",
    examples=(
        "frostline state push KeePassium vault.kdbx                Documents/vault.kdbx (On My iPhone > KeePassium)",
        "frostline state push Delta game.nes --to files             On My iPhone (the document picker lists it)",
        'frostline state push MyApp seed.json "Library/Application Support/seed.json" --to home',
    ),
)


@dataclass(frozen=True, slots=True)
class StateListArgs:
    """This command has no command-specific options."""


STATE_LIST = Command[StateListArgs, Host, Result](
    name="state list",
    args_type=StateListArgs,
    handler=LazyHandler("host_reads", "served_by_core"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="your apps' kept data (kept across down/up, as on the simulator) and your named snapshots, in one list",
    examples=("frostline state list", "frostline state list --json"),
)


@dataclass(frozen=True, slots=True)
class StateClearArgs:
    app: str | None = flag(
        None,
        "app",
        nargs="?",
        help="the app (added name, bundle id or .app path)",
    )
    all: bool = flag(
        False,
        "--all",
        action="store_true",
        help="every app's data on this device",
    )
    keep_keychain: bool = flag(
        False,
        "--keep-keychain",
        action="store_true",
        help="keep the app's keychain items (as a Mac simulator reinstall does)",
    )
    private: bool = flag(
        False,
        "--private",
        action="store_true",
        help="with --all: end a private device (up --private) and erase all it saved, with its key or without; no key opens the records of its runs any more",
    )


STATE_CLEAR = Command[StateClearArgs, Host, Result](
    name="state clear",
    args_type=StateClearArgs,
    handler=LazyHandler("host_reads", "served_by_core"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="erase an app's kept data on this device (the app must be stopped)",
    examples=(
        'frostline state clear "Ice Cubes"     erase one app\'s data on this device',
        "frostline --device d2 state clear --all",
    ),
)


@dataclass(frozen=True, slots=True)
class StateSaveArgs:
    name: str | None = flag(
        None,
        "name",
        metavar="NAME",
        help="the snapshot's name (letters, digits, hyphens)",
    )
    app: str | None = flag(
        None,
        "--app",
        metavar="APP",
        help="the stopped app whose data is saved (added name or bundle id)",
    )
    replace: bool = flag(
        False,
        "--replace",
        action="store_true",
        help="replace a snapshot of this name (default: refuse)",
    )


STATE_SAVE = Command[StateSaveArgs, Host, Result](
    name="state save",
    args_type=StateSaveArgs,
    handler=LazyHandler("host_reads", "served_by_core"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="save a stopped app's data as a named snapshot",
    examples=("frostline state save signed-in --app MyApp   (after frostline down)",),
)


@dataclass(frozen=True, slots=True)
class StateRestoreArgs:
    name: str | None = flag(None, "name", metavar="NAME", help="the snapshot's name")


STATE_RESTORE = Command[StateRestoreArgs, Host, Result](
    name="state restore",
    args_type=StateRestoreArgs,
    handler=LazyHandler("host_reads", "served_by_core"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="clone a named snapshot into this device's empty store of that app",
    examples=("frostline state restore signed-in",),
)


@dataclass(frozen=True, slots=True)
class StateRmArgs:
    name: str | None = flag(None, "name", metavar="NAME", help="the snapshot's name")


STATE_RM = Command[StateRmArgs, Host, Result](
    name="state rm",
    args_type=StateRmArgs,
    handler=LazyHandler("host_reads", "served_by_core"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="delete one of your snapshots",
    examples=("frostline state rm signed-in",),
)


@dataclass(frozen=True, slots=True)
class DownArgs:
    timeout: float = flag(240, "--timeout", convert=float, help="seconds, default 240")
    no_refill: bool = flag(
        False, "--no-refill", visibility=Visibility.HIDDEN, action="store_true"
    )
    all: bool = flag(
        False,
        "--all",
        action="store_true",
        help="stop every device of yours (on a shared box only your own; never the "
        "runtime's background device) and report what is left",
    )
    wait: bool = flag(
        False,
        "--wait",
        action="store_true",
        help="wait until no process of the device (with --all: of those devices) is left, up to --timeout, then say so",
    )
    session: str | None = flag(
        None,
        "--session",
        metavar="SID",
        help="stop only this session: when the device runs another session now (or none), "
        "nothing is stopped and the answer says so (not_current). For scripts and tools that mean the session they started or saw",
    )
    started_before: float | None = flag(
        None,
        "--started-before",
        convert=float,
        visibility=Visibility.HIDDEN,
        metavar="EPOCH",
    )
    unclaimed: bool = flag(
        False,
        "--only-unclaimed",
        visibility=Visibility.HIDDEN,
        dest="unclaimed",
        action="store_true",
    )
    why: str | None = flag(None, "--why", visibility=Visibility.HIDDEN)


DOWN = Command[DownArgs, Host, Result](
    name="down",
    args_type=DownArgs,
    handler=LazyHandler("host_reads", "served_by_core"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    examples=(
        "frostline down",
        "frostline down --all --wait   (every device of this account, whoever started it, and check that nothing is left)",
    ),
)


@dataclass(frozen=True, slots=True)
class RelaunchArgs:
    timeout: float = flag(120, "--timeout", convert=float, help="seconds, default 120")
    clear_state: bool = flag(
        False,
        "--clear-state",
        action="store_true",
        help=(
            "start from the launch-time app data (Maestro clearState): erases this app's saved data, but the running "
            "device keeps this app's system caches (map tiles, trust database); for a cold device use frostline up --clear-state"
        ),
    )
    app: str | None = flag(
        None,
        "--app",
        help="run this .app build instead (restaged and verified; needs a session with the device host: up --dev). "
        "The device jobs and LaunchServices stay up",
    )
    until: str = flag(
        "ready",
        "--until",
        choices=("first-ui", "ready"),
        help="return at the first UI frame, or when ready (default)",
    )
    _member_app_snapshot: str | None = None
    _core_registry_app: str | None = None
    # the global --deadline (no flag of its own): relaunch plans its waits inside the caller's limit (REVIEW-1586 B3)
    deadline: float | None = None


RELAUNCH = Command[RelaunchArgs, Host, Result](
    name="relaunch",
    args_type=RelaunchArgs,
    handler=LazyHandler("host_reads", "served_by_core"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
)


@dataclass(frozen=True, slots=True)
class ForkArgs:
    name: str | None = flag(
        None, "name", nargs="?", metavar="NAME", help="its name (default PARENT-fN)"
    )
    url: str | None = flag(
        None, "--url", metavar="URL", help="a deep link to open on the fork"
    )
    ends: str | None = flag(
        None, "--ends", choices=("run", "session"), help="what ends it (session)"
    )
    wait: float | None = flag(
        None, "--wait", convert=float, metavar="S", help="prefs wait (default: flush)"
    )
    for_run: str | None = flag(None, "--for-run", help=argparse.SUPPRESS)
    deadline: float | None = None  # the global --deadline (no flag of its own)


FORK = Command[ForkArgs, Host, Result](
    name="fork",
    args_type=ForkArgs,
    handler=LazyHandler("host_reads", "served_by_core"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="start a new device with this running device's app data as of now (the app starts fresh: memory is not copied)",
    examples=(
        "frostline --device a fork            a-f1: a's app, a's data, on its first screen",
        "frostline --device a fork b --url myapp://cart",
    ),
)


@dataclass(frozen=True, slots=True)
class TestArgs:
    target: str | None = flag(
        None,
        "target",
        help="the test products directory (with the .xctestrun) or the .app / .xctest in it",
    )
    xctestrun: str | None = flag(
        None,
        "--xctestrun",
        help="the .xctestrun file (default: the only one next to TARGET)",
    )
    target_name: str | None = flag(
        None,
        "--target",
        dest="target_name",
        help="TestTarget (BlueprintName) when the .xctestrun has several",
    )
    name: str | None = flag(
        None,
        "--name",
        help="the name of this test run (its results are RUNS/NAME.test); default test-<UTC time>",
    )
    replace: bool = flag(
        False,
        "--replace",
        action="store_true",
        help="with --name: run again under a name that was used before (its old results are removed)",
    )
    minutes: int = flag(
        10,
        "--minutes",
        convert=Converter.MINUTES,
        metavar="N",
        help="bound of each iteration: wall-clock minutes, 1..1440 (default 10)",
    )
    max_iterations: int = flag(
        6,
        "--max-iterations",
        convert=int,
        help="relaunches after a crash or hang (each skips started tests)",
    )
    max_tests_per_session: str | None = flag(
        None,
        "--max-tests-per-session",
        metavar="N|auto",
        help="lab 2 C173: run the bundle in sessions of N tests (auto: sized "
        "from the measured per-test time to end before --minutes); one summary and JUnit file for all of them. "
        "Swift Testing @Test functions are not split",
    )
    no_progress_retries: int = flag(
        2,
        "--no-progress-retries",
        convert=int,
        metavar="N",
        help="lab 3 v62: relaunch up to N times in a row when an iteration started no new test (a host crash "
        "that lands between tests); progress resets the count. 0 = stop at the first such iteration",
    )
    keep_products: bool = flag(
        False,
        "--keep-products",
        action="store_true",
        help="lab 3 v62: keep the copy of the products the run makes (frostline-apps/xct-*); removed by default",
    )
    test_hang: int = flag(
        150,
        "--test-hang",
        convert=int,
        help="a test with no result line after this many seconds is stopped (0 = off)",
    )
    time_scale: int = flag(
        1,
        "--time-scale",
        convert=int,
        metavar="N",
        help="device clocks at 1/N (frostline up --time-scale); "
        "--test-hang and the stall bound are app seconds",
    )
    status_bar_time: str | None = flag(
        None,
        "--status-bar-time",
        metavar="H:MM",
        help=H.STATUS_BAR_TIME_HELP,
        convert=H.status_bar_time,
    )
    stall: int = flag(
        240,
        "--stall",
        convert=int,
        help="stop when the test process printed no suite line after this many seconds",
    )
    evidence_dir: str | None = flag(
        None, "--evidence-dir", visibility=Visibility.HIDDEN
    )
    junit: str | None = flag(
        None, "--junit", help="JUnit XML output path (default RUN.test/junit.xml)"
    )
    variant: str = flag(
        "",
        "--variant",
        help="diagnostic launch variant tokens (as up; e.g. a bisect core-<name>)",
    )
    reduce_motion: str | None = flag(
        None,
        "--reduce-motion",
        nargs="?",
        const="on",
        choices=("on", "off"),
        help="Settings > Accessibility > Motion > Reduce Motion for this device; kept for later launches until set again, as on a simulator",
    )
    non_blinking_cursor: str | None = flag(
        None,
        "--non-blinking-cursor",
        nargs="?",
        const="on",
        choices=("on", "off"),
        help="Settings > Accessibility > Motion > Prefer Non-Blinking Cursor for this device; kept for later launches until set again, as on a simulator",
    )
    autocorrect: str | None = flag(
        None,
        "--autocorrect",
        nargs="?",
        const="on",
        choices=("on", "off"),
        help="Settings > General > Keyboard > Auto-Correction (on by default; --autocorrect off turns it off) for this device; kept for later launches until set again, as on a simulator",
    )
    prediction: str | None = flag(
        None,
        "--prediction",
        nargs="?",
        const="on",
        choices=("on", "off"),
        help="Settings > General > Keyboard > Predictive Text (on by default; --prediction off turns it off) for this device; kept for later launches until set again, as on a simulator",
    )
    language: str | None = flag(
        None,
        "--language",
        help="the device language for the run, e.g. fr-FR (as frostline up --language; default en-US "
        "on a new device). XCUIApplication launchArguments -AppleLanguages still win in the app, as on the Mac",
    )
    locale: str | None = flag(
        None,
        "--locale",
        help="the device region format, e.g. fr_FR (as frostline up --locale)",
    )
    device_type: str | None = flag(
        None,
        "--device-type",
        metavar="NAME",
        help="device screen size and identity (as frostline up --device-type; list: frostline device types)",
    )
    same_path: tuple[str, ...] = flag(
        (),
        "--same-path",
        action="append",
        metavar="HOST[=GUEST]",
        help="also show this host directory at its own path inside the device (e.g. the project source a test reads)",
    )
    same_path_rw: bool = flag(
        False,
        "--same-path-rw",
        action="store_true",
        help="the test may write in the --same-path folders; the files it adds or changes come back in the test's folder "
        "(test_dir) under same-path/N/, N counting --same-path from 0. Your folders are not changed",
    )
    no_same_path: bool = flag(
        False, "--no-same-path", action="store_true", help="products at their map only"
    )
    list: bool = flag(
        False,
        "--list",
        action="store_true",
        help="print the bundle's test identifiers (Class/method) and the ones "
        "the .xctestrun selects, without running anything (unit and UI bundles)",
    )
    path_alias: tuple[str, ...] = flag(
        (), "--path-alias", visibility=Visibility.HIDDEN, action="append"
    )
    clear_state: bool = flag(
        False,
        "--clear-state",
        action="store_true",
        help="erase the test host app's saved data on this device first (a "
        "fresh target app)",
    )
    keychain: bool = flag(
        False,
        "--keychain",
        action="store_true",
        help="with --clear-state: also delete the host app's keychain items (the "
        "default)",
    )
    keep_keychain: bool = flag(
        False,
        "--keep-keychain",
        action="store_true",
        help="with --clear-state: keep the host app's keychain items",
    )
    force: bool = flag(
        False,
        "--force",
        action="store_true",
        help="with --clear-state: also delete a group container another installed app "
        "on this device uses (default: keep it, warn)",
    )
    cpus: str | None = flag(
        None,
        "--cpus",
        help="CPU budget: share (the device default: the host CPUs shared, less any a --cpus N device holds; pools sized to the fair share), auto (a fair block of the host CPUs; live devices are re-split), "
        "all, a list like 0-2,5, or a count N (N dedicated CPUs, never "
        "re-split: use it for motion and timing reviews). The JSON states the budget as app_cpus",
    )
    slots: int | None = flag(
        None,
        "--slots",
        convert=int,
        choices=range(1, 65),
        metavar="N",
        help="with --cpus auto: split the host into at least N blocks; with share: size the pools for N devices (default: live devices + 1; FROSTLINE_DEVICE_SLOTS)",
    )


TEST = Command[TestArgs, Host, Result](
    name="test",
    args_type=TestArgs,
    handler=LazyHandler("host_reads", "served_by_core"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="canon4.9: run an XCTest bundle (JUnit XML + summary)",
)


LIFECYCLE_COMMANDS = (
    ADD,
    REMOVE,
    PUSH_FILE,
    STATE_LIST,
    STATE_CLEAR,
    STATE_SAVE,
    STATE_RESTORE,
    STATE_RM,
    DOWN,
    RELAUNCH,
    FORK,
    TEST,
)


# Logs


@dataclass(frozen=True, slots=True)
class LogsArgs:
    js: bool = flag(False, "--js", group="source", action="store_true", help="JS only")
    native: bool = flag(
        False,
        "--native",
        group="source",
        action="store_true",
        help="the app process stderr: the app's own lines (NSLog, print, crashes); --all adds the runtime's",
    )
    app_stdout: bool = flag(
        False,
        "--app-stdout",
        group="source",
        action="store_true",
        help="the app process stdout",
    )
    launcher: bool = flag(
        False,
        "--launcher",
        group="source",
        action="store_true",
        help="what the launcher wrote for the run (run-sh.log)",
    )
    service: str | None = flag(
        None,
        "--service",
        group="source",
        metavar="NAME",
        help="a device service's stderr; `--service list` names the ones this run has",
    )
    run: str | None = flag(
        None,
        "--run",
        metavar="NAME",
        help="read a run record instead of the live session: last, or a run name (frostline run list). Lines are scrubbed of secrets",
    )
    all: bool = flag(
        False,
        "--all",
        action="store_true",
        help="--native: also the runtime's own lines (frostline-*, linux-display, darling:, FLIndiumMetal, unimplemented syscalls, the write guard, objc duplicates inside the runtime), hidden by default",
    )
    since: float | None = flag(
        None, "--since", convert=float, help="js only: how many seconds back to show"
    )
    cursor: int | None = flag(
        None, "--cursor", convert=int, help="byte offset from a previous call"
    )
    broker_window: str | None = flag(
        None, "--broker-window", visibility=Visibility.HIDDEN
    )
    tail: int | None = flag(
        None,
        "--tail",
        convert=int,
        help="the last N lines (N matches with --grep), read back from the end of the whole file",
    )
    head: int | None = flag(
        None,
        "--head",
        convert=int,
        help="with --run: the first N lines (N matches with --grep) instead of the last",
    )
    grep: str | None = flag(
        None,
        "--grep",
        help='a Python regular expression (a|b for "a or b"). With --run the whole file is searched and the answer '
        "says how many lines matched (matches) and how many it does not show (not_shown)",
    )
    source: str | None = flag(
        None,
        "--source",
        group="source",
        choices=("js", "native", "app-stdout"),
        help="which log, by the name a script gives it: the same as --js, --native or --app-stdout",
    )


LOGS = Command[LogsArgs, Host, Result](
    name="logs",
    args_type=LogsArgs,
    handler=LazyHandler("observation", "core_only"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    examples=("frostline logs --native --tail 40", "frostline logs --grep Error"),
)


LOGS_COMMANDS = (LOGS,)


# Autopsy


@dataclass(frozen=True, slots=True)
class AutopsyArgs:
    run: str | None = flag(
        None,
        "--run",
        help='a run name (frostline run list), the path of a run folder in the runs folder, or "last" (default: the selected device\'s current or last run)',
    )


AUTOPSY = Command[AutopsyArgs, Host, Result](
    name="autopsy",
    args_type=AutopsyArgs,
    handler=LazyHandler("observation", "core_only"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="fast structured JSON forensics bundle for a crashed, hung or failed run",
    examples=(
        "frostline autopsy --json",
        "frostline autopsy --run last --json",
        "frostline --device d2 autopsy --json",
    ),
)


AUTOPSY_COMMANDS = (AUTOPSY,)


# Report


@dataclass(frozen=True, slots=True)
class ReportArgs:
    run: str | None = flag(
        None, "--run", help="a run directory or session id (default: the last session)"
    )
    out: str = flag(
        ".", "--out", help="write the bundle into this directory (default: .)"
    )
    max_mb: float = flag(
        25.0, "--max-mb", convert=float, help="bundle size cap in MB (default 25)"
    )
    shots: int = flag(
        6, "--shots", convert=int, help="how many screenshots to include (default 6)"
    )
    redact: str | None = flag(
        None, "--redact", help="optional JSON file of extra secret values to redact"
    )


REPORT = Command[ReportArgs, Host, Result](
    name="report",
    args_type=ReportArgs,
    handler=LazyHandler("observation", "core_only"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="one scrubbed, audited .tar.gz bug bundle for the last session (never uploads)",
    examples=(
        "frostline report",
        "frostline report --run DIR",
        "frostline report --run SID --out /tmp --max-mb 25",
    ),
)


REPORT_COMMANDS = (REPORT,)


# Observation


OBSERVATION_COMMANDS = (
    LOOK,
    SHOT,
    BLOB,
    SESSION,
    ENROLL,
    CLAIM,
    EVIDENCE,
)


# Status


@dataclass(frozen=True, slots=True)
class StatusArgs:
    pass


STATUS = Command[StatusArgs, Host, Result](
    name="status",
    args_type=StatusArgs,
    handler=LazyHandler("host_reads", "served_by_core"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
)


# Up


@dataclass(frozen=True, slots=True)
class UpArgs:
    target: str | None = flag(
        None,
        "target",
        nargs="?",
        help='an added app by name (frostline app list), "settings", or a .app path',
    )
    name: str | None = flag(
        None,
        "--name",
        help="session name ([0-9A-Za-z.-]+); default agent-<UTC time>",
        visibility=Visibility.ADVANCED,
    )
    minutes: int | None = flag(
        None,
        "--minutes",
        metavar="N",
        help="how long the session may live, in HOST (wall-clock) minutes whatever --time-scale is: any whole number 1..1440 (default 23; `frostline status` shows remaining_s). The app's clock runs at 1/N of that: --minutes 240 --time-scale 6 is 40 app minutes. For A app minutes ask --minutes A x N",
        convert=Converter.MINUTES,
    )
    no_recipe: bool = flag(
        False,
        "--no-recipe",
        action="store_true",
        help="do not replay the options of this app's last launch that worked (frostline app list shows them)",
        visibility=Visibility.ADVANCED,
    )
    variant: str | None = flag(
        None,
        "--variant",
        help="launch variant tokens joined by + (ALPHA-KNOWN-ISSUES.md names the ones to try)",
    )
    profile: str | None = flag(
        None,
        "--profile",
        choices=("warm", "lean"),
        help="device profile (default warm, or FROSTLINE_DEVICE_PROFILE): warm starts the keyboard service in the background after the first screen; lean leaves it to its first use (a first keyboard 0.25 s slower). In both, the document picker and share services start on first use (about 1.3 s and 1.4 s slower the first time; --variant pwpicker+pwsharingd starts them early). Location services stay warm in both",
    )
    timeout: float | None = flag(
        None,
        "--timeout",
        help="host seconds to wait for ready, independent of --time-scale (default 240)",
        convert=float,
        visibility=Visibility.ADVANCED,
    )
    fixture_route: tuple[str, ...] = flag(
        (), "--fixture-route", action="append", visibility=Visibility.HIDDEN
    )
    time_scale: int | None = flag(
        None,
        "--time-scale",
        metavar="N",
        help="run the device clocks at 1/N (2..1000): a slow renderer completes every frame; timings report wall and app time",
        convert=int,
    )
    scale: int | None = flag(
        None,
        "--scale",
        choices=(1, 2, 3),
        help="the screen scale the app sees (default: the device's own, 3 = @3x on an iPhone, e.g. 1206x2622 px on iPhone 17, 2 on an iPad, as on Apple's simulator, and 1 for apps that draw their whole screen on the GPU: Flutter, Compose Multiplatform, games, SpriteKit/GLKit/OpenGLES; --scale 1 opts out); taps, ui-tree, screenshots and recordings stay in the device's points",
        convert=int,
    )
    device_type: str | None = flag(
        None,
        "--device-type",
        metavar="NAME",
        help='device screen size and identity: an id (iphone-16, iphone-17, iphone-air, iphone-16-plus, iphone-17-pro-max, ipad-a16), a model name ("iPhone 16 Pro"), or WxH (393x852); default: iphone-17 (402x874). List: frostline device types',
    )
    runtime: str | None = flag(
        None,
        "--runtime",
        metavar="VERSION",
        help="the iOS runtime the device runs, by version (27.2) or setup key: one that frostline setup --key KEY set up and derived (frostline setup --list); default: the kit's default runtime",
    )
    no_wait: bool = flag(
        False,
        "--no-wait",
        action="store_true",
        help="return at once; poll frostline status",
        visibility=Visibility.ADVANCED,
    )
    app: str | None = flag(
        None, "--app", help="the path of a simulator .app (or give its name as NAME)"
    )
    dev: bool = flag(
        False,
        "--dev",
        action="store_true",
        help="edit loop: keep the device host up, so `frostline relaunch --app PATH` swaps in a new build without a new session",
    )
    ui_timeout: float | None = flag(
        None,
        "--ui-timeout",
        help="host seconds to wait for the first screen, independent of --time-scale (default 300)",
        convert=float,
    )
    app_arg: tuple[str, ...] = flag(
        (),
        "--app-arg",
        action=Converter.ORDERED_ARG,
        help="one more public launch argument for the app (repeatable). Pass credentials using --secrets.",
    )
    secrets: str | None = flag(
        None,
        "--secrets",
        help="a JSON object of name -> value (a fixture's 0600 secrets.json; - = stdin) for --secret-env and --secret-arg; values are never printed, logged or kept in the session",
    )
    secret_env: tuple[str, ...] = flag(
        (),
        "--secret-env",
        action="append",
        metavar="VAR=NAME",
        help="the app's environment variable VAR = the secret NAME (repeatable)",
    )
    secret_arg: str | None = flag(
        None,
        "--secret-arg",
        action=Converter.ORDERED_ARG,
        dest="app_arg",
        metavar="NAME",
        help="one more launch argument: the secret NAME's value, in order with --app-arg (repeatable; unavailable to team members, use --secret-env). The app gets the value; every Linux command line holds a placeholder",
    )
    appearance: str | None = flag(
        None, "--appearance", choices=("light", "dark"), help="light or dark mode"
    )
    posture: str | None = flag(
        None,
        "--posture",
        choices=("closed", "half", "open"),
        help="foldable posture at launch (iOS 27.1+ runtimes): half grants a division scene region (UIView reservedRegions(kind: .division)); change it live with `frostline device posture`",
    )
    language: str | None = flag(
        None,
        "--language",
        help="the device language, e.g. fr-FR (default: what the device has; a new device has en-US, as on the Mac simulator); kept for later launches, like Settings > Language & Region",
    )
    locale: str | None = flag(
        None,
        "--locale",
        help="the device region format, e.g. fr_FR (default: from --language, else en_US)",
    )
    timezone: str | None = flag(
        None,
        "--timezone",
        metavar="ZONE",
        help="the device time zone, e.g. America/New_York (default: your TZ, else this machine's zone, as a simulator follows its Mac); the status bar clock and the app's dates follow it",
    )
    status_bar_941: bool = flag(
        False,
        "--status-bar-941",
        action="store_true",
        help="a tidy status bar: 9:41, full bars, full battery (--status-bar-time sets another time and wins over it)",
    )
    status_bar_time: str | None = flag(
        None,
        "--status-bar-time",
        metavar="H:MM",
        help=H.STATUS_BAR_TIME_HELP,
        convert=H.status_bar_time,
    )
    auto_allow_alerts: bool = flag(
        False,
        "--auto-allow-alerts",
        action="store_true",
        help="answer permission alerts with Allow at once (CI); default: they appear and wait for a tap, as on the Mac",
    )
    app_logs: bool = flag(
        False,
        "--app-logs",
        action="store_true",
        help="the app's Logger and os_log lines, debug ones too, in frostline logs --native, and its print lines at once in logs --app-stdout, as Xcode's console shows them (default: only NSLog lines come at once; the system log is off in the app)",
    )
    own_localhost: bool = flag(
        False,
        "--own-localhost",
        group="localhost",
        action="store_true",
        help="give the app a localhost of its own, for an app you do not trust: it reaches no server of this machine (databases, dev servers, debug ports), only what frostline net forward PORT --localhost opens to it; it sees only the few folders of this machine that it needs, another machine name, and none of this machine's processes (this launch only; for every launch of your account, and the only way for frostline test: touch ~/.config/frostline/own-localhost; default: localhost is this machine, as in Apple's simulator)",
    )
    machine_localhost: bool = flag(
        False,
        "--machine-localhost",
        group="localhost",
        action="store_true",
        help="the app's localhost is this machine for this launch, where your account asks for a localhost of its own for every launch",
    )
    instant_navigation: bool = flag(
        False,
        "--instant-navigation",
        action="store_true",
        help="pushes, pops and zooms land at once, for runs that only want the result; not for judging motion (this launch only; sheets still move)",
    )
    keychain: bool = flag(
        False,
        "--keychain",
        action="store_true",
        help="with --clear-state: also delete the app's keychain items (the default)",
        visibility=Visibility.ADVANCED,
    )
    keep_keychain: bool = flag(
        False,
        "--keep-keychain",
        action="store_true",
        help="with --clear-state: keep the app's keychain items (as a Mac simulator reinstall does)",
        visibility=Visibility.ADVANCED,
    )
    force: bool = flag(
        False,
        "--force",
        action="store_true",
        help="with --clear-state: also delete a group container another installed app on this device uses (default: keep it, warn)",
        visibility=Visibility.ADVANCED,
    )
    from_device: str | None = flag(
        None,
        "--from",
        dest="from_device",
        metavar="SNAPSHOT",
        help="start with a named app-data snapshot (another device's data: frostline --device SRC fork NEW)",
    )
    label: str | None = flag(
        None,
        "--label",
        metavar="NAME",
        help="a name shown beside the device name in devices and status, for this session only (it never selects a device)",
    )
    private: str | None = flag(
        None,
        "--private",
        metavar="FILE",
        help="a private device: only commands with the key in FILE reach it (your file, mode 0600; make one: (umask 077; head -c 32 /dev/urandom | base64 > FILE)). Later commands name the file in FROSTLINE_DEVICE_KEY. What its apps save stays private after down, until state clear --all --private. It keeps out other pages, scripts and mistakes, not a program that runs as your account",
    )
    take_over_data: str | None = flag(
        None,
        "--take-over-data",
        metavar="SESSION",
        help="end the exact session named by the saved-data busy error and then start with its data",
    )
    clear_state: bool = flag(
        False,
        "--clear-state",
        action="store_true",
        help="erase this app's saved data on this device first (a fresh install); by default an app finds the data it saved in its last session, as on the simulator",
    )
    exec_host: bool = flag(
        False,
        "--exec-host",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    idle: str | None = flag(
        None,
        "--idle",
        help=argparse.SUPPRESS,
    )
    ephemeral: bool = flag(
        False,
        "--ephemeral",
        action="store_true",
        help="neither read nor save app data (internal launches)",
        visibility=Visibility.ADVANCED,
    )
    standby: bool = flag(
        False,
        "--standby",
        action="store_true",
        help="warm pool: boot this device up to its device host and wait for the next `up APP` on it (the pool does this after a `down` by itself). APP (default settings) only sets the launch decisions (screen scale, Metal, WebKit bridge); it is never started",
        visibility=Visibility.ADVANCED,
    )
    standby_idle: str | None = flag(
        None,
        "--standby-idle",
        metavar="MIN",
        help="with --standby: end the standby after MIN minutes without a claim (default 30; 0 = at the session bound)",
        visibility=Visibility.ADVANCED,
    )
    no_warm: bool = flag(
        False,
        "--no-warm",
        action="store_true",
        help="launch plain even when this device has a ready standby (the warm pool: an `up` takes the device's standby by itself when its settings match; the result's warm.path says which)",
        visibility=Visibility.ADVANCED,
    )
    location: str | None = flag(
        None,
        "--location",
        help="the simulated location LAT,LON (default: none, as a fresh Mac Simulator reports no location)",
    )
    requires: str | None = flag(
        None,
        "--requires",
        metavar="NAMES",
        help="launch only if these iOS capabilities are available here, comma-separated (as doctor --requires); otherwise refuse with the reason",
    )
    sigtrace: bool = flag(
        False,
        "--sigtrace",
        action="store_true",
        help="bpftrace signal trace into RUN/sigtrace.txt (capped at 2 MB)",
        visibility=Visibility.ADVANCED,
    )
    cpus: str | None = flag(
        None,
        "--cpus",
        help="CPU budget: share (the device default: the host CPUs shared, less any a --cpus N device holds; pools sized to the fair share), auto (a fair block of the host CPUs; live devices are re-split), all, a list like 0-2,5, or a count N (N dedicated CPUs, never re-split: use it for motion and timing reviews). The JSON states the budget as app_cpus",
    )
    slots: int | None = flag(
        None,
        "--slots",
        choices=range(1, 65),
        metavar="N",
        help="with --cpus auto: split the host into at least N blocks; with share: size the pools for N devices (default: live devices + 1; FROSTLINE_DEVICE_SLOTS)",
        convert=int,
    )
    queue: int | None = flag(
        None, "--queue", nargs="?", const=600, metavar="S", convert=int, help=QUEUE_HELP
    )
    state: str | None = flag(None, "--state", metavar="RUN:STATE", help=STATE_HELP)
    paused: bool = flag(False, "--paused", action="store_true", help=PAUSED_HELP)
    dev_overlay: str | None = None
    _member_app_snapshot: str | None = None
    _core_registry_app: str | None = None


UP = Command[UpArgs, Host, Result](
    name="up",
    args_type=UpArgs,
    handler=LazyHandler("up", "run"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary='launch an app and wait for its first screen. Each agent passes its own --device NAME: agents that omit it share the device "default"',
    description="The result includes wall seconds for preparation, device boot, app install, launch, first frame and settling, plus this launch’s cache admission. Unknown phases are null.",
    examples=(
        'frostline up "Ice Cubes"            an added app, by name',
        "frostline up settings                iOS Settings (no app needed)",
        "frostline up --app /path/to/MyApp.app",
        "frostline up MyApp --appearance dark",
        "frostline up MyApp --json    (agents: one JSON object)",
        "frostline up --help-all           every option, including diagnostics",
    ),
)
