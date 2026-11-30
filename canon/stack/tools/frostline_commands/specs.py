"""CLI flags, help, and catalog metadata shared by parser and generators."""

import argparse
from dataclasses import dataclass

import frostline_human as H

from .defaults import EXPECT_TIMEOUT_S as EXPECT_TIMEOUT_S
from .defaults import KICK_MS, KICK_PT, LOOP_SHARE, SCROLL_MAX_PAGES, WAIT_STILL_S
from .host import Host
from .interactive_specs import BLOB as BLOB
from .interactive_specs import CLAIM as CLAIM
from .interactive_specs import ENROLL as ENROLL
from .interactive_specs import EVIDENCE as EVIDENCE
from .interactive_specs import LOOK as LOOK
from .interactive_specs import OWNER as OWNER
from .interactive_specs import SCREENSHOT as SCREENSHOT
from .interactive_specs import SESSION as SESSION
from .interactive_specs import SHOT as SHOT
from .interactive_specs import STATS as STATS
from .interactive_specs import TAP as TAP
from .interactive_specs import UI_TREE as UI_TREE
from .interactive_specs import EvidenceArgs as EvidenceArgs
from .interactive_specs import LookArgs as LookArgs
from .interactive_specs import ScreenshotArgs as ScreenshotArgs
from .interactive_specs import ShotArgs as ShotArgs
from .interactive_specs import StatsArgs as StatsArgs
from .interactive_specs import TapArgs as TapArgs
from .interactive_specs import UiTreeArgs as UiTreeArgs
from .schema import (
    CodeMode,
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
        help="maximum app seconds (default up to 10 within the native raw budget; wall:S = host seconds; at most 1200 s on the host)",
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
    start_on_motion: bool = flag(
        False,
        "--start-on-motion",
        action="store_true",
        help="keep the still first frame, then start the --seconds clock at the first new presented frame",
    )
    motion_timeout: float = flag(
        30.0,
        "--motion-timeout",
        convert=float,
        metavar="S",
        help="with --start-on-motion: give up (exit 17, still) after S app seconds without a new frame (default 30)",
    )
    min_frames: int = flag(
        2,
        "--min-frames",
        convert=int,
        metavar="K",
        help="fewer than K frames, or a screen that never changed, is the error `still` (exit 17); the take is "
        "kept. 1 = a still take is fine (default 2)",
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
    watch_window: bool = flag(
        False, "--watch-window", visibility=Visibility.HIDDEN, action="store_true"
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
        help="also encode video.mkv (VFR H.264, each frame at its own ms) with ffmpeg if present",
    )
    video_format: str | None = flag(
        None,
        "--video-format",
        choices=("mkv", "mp4"),
        help="encode the take as this format (default with --video is mkv)",
    )
    trim_idle: str | None = flag(
        None,
        "--trim-idle",
        help="cap still holds in the encoded video at this many app seconds, preserving the original frames",
    )
    no_audio: bool = flag(
        False,
        "--no-audio",
        action="store_true",
        help="--video without the device audio track (muxed by default when the session captures audio)",
    )
    raw: bool = flag(
        False,
        "--raw",
        action="store_true",
        help="frames.raw (RGBA back to back) instead of PNGs: fastest, largest (a 3x frame is 12.6 MB), "
        "and no video: leave it off for a take you want to watch (PNG is the default)",
    )
    adaptive_rate: bool = flag(
        False,
        "--adaptive-rate",
        action="store_true",
        help="let the adaptive frame rate drop the display to 30 Hz during the take when the CPUs "
        "are oversubscribed (default: the take holds 60 Hz; summary.json frame_rate says which)",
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
        help="a safety stop: the take ends when what it has written passes this (default: sized from the duration and frame rate, with 2 GB reserved on disk; native uses the device pacing rate and keeps a 4 GB cap when the duration is omitted; the raw frames the device writes count unless --release-raw frees them: 12.6 MB each at 3x). What a frame costs: "
        "the 402x874 screen is 1.4 MB raw at 1x, 5.6 MB at 2x, 12.6 MB at 3x (PNG files are about a third of that; --native "
        "writes every presented frame raw first). A screen that moves all the time presents 60 frames a second: 3x fills 4096 MB "
        "in about 5 app seconds, 40000 MB in 53. Native preflight budgets the raw writes even with --release-raw. "
        "--fps reduces kept frames and video.",
    )
    quality: str | None = flag(
        None,
        "--quality",
        choices=("fast", "full"),
        help="--native takes: fast (default) encodes video.mkv as the frames arrive (x264 ultrafast crf 23, "
        "about 22 KB a frame; the raw frames the device writes meanwhile are removed when the take ends); full keeps every frame lossless as a PNG (about 200 KB a frame at 3x, "
        "also made as they arrive) for strips, motion and a clip people will watch. --raw keeps the unencoded frames (12.6 MB each at 3x)",
    )
    release_raw: bool = flag(
        False,
        "--release-raw",
        action="store_true",
        help="advanced, --native: free the disk behind each raw frame once it is encoded (fallocate). "
        "MEASURED to stall the device frame writer on one kit, so off by default: the raw file keeps its size and --max-mb counts it",
    )
    fps: float | None = flag(
        None,
        "--fps",
        convert=float,
        metavar="N",
        help="keep at most N presented frames per APP second (one per 1000/N ms of app time, "
        "whatever the time scale): 15 fps for 95 s is 1425 frames. The rest are not written or encoded. With --native the device still writes every present raw, so --fps thins the video, not the raw file that --max-mb counts. Not with --every",
    )
    every: float | None = flag(
        None,
        "--every",
        convert=float,
        metavar="MS",
        help="keep at most one presented frame per MS milliseconds of APP time (--fps 10 = --every 100)",
    )
    slowmo: int | None = flag(
        None,
        "--slowmo",
        convert=int,
        metavar="N",
        help="the session must run at --time-scale N; implies --strip and --motion",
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
    motion: bool = flag(
        False,
        "--motion",
        action="store_true",
        help="also export every frame's layer values to DIR/motion (frostline motion)",
    )
    raw_out: str | None = None
    core_record_work: str | None = None
    core_record_session: str | None = None
    core_record_instance: str | None = None


RECORD = Command[RecordArgs, Host, Result](
    name="record",
    args_type=RecordArgs,
    handler=LazyHandler("capture", "record"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    examples=(
        "frostline record /tmp/take --seconds 10   (every presented frame + its present time)",
        "frostline record /tmp/take --native --seconds 5 --video   (every frame at the app's scale: 3x by default)",
        "frostline record /tmp/take --background ... frostline record --stop /tmp/take",
        "frostline record /tmp/game --seconds 5 --region 0,120,402,600 --video",
    ),
    manifest_verbs={
        "record": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.RENDER.record.r_record",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "screen": True,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": None,
                "serve_scope": ["drive"],
            },
            "kit": [
                "frostline.py",
                "frostline_audio.py",
                "frostline_commands/capture.py",
                "frostline_commands/host.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_motion.py",
                "frostline_parser.py",
                "frostline_record.py",
                "frostline_region_record.py",
                "frostline_sessions.py",
                "frostline_users.py",
            ],
            "policy": ["record", "free"],
            "skill": True,
            "cli_only": "Use code mode for typed device operations.",
        }
    },
)


@dataclass(frozen=True, slots=True)
class MotionArgs:
    action: str | None = flag(
        None,
        "action",
        choices=("start", "stop", "status", "list", "timeline", "analyze", "stutter"),
    )
    dir: str | None = flag(
        None,
        "dir",
        nargs="?",
        help="the export directory (stop writes it; the others read it; default: the last stop)",
    )
    element: str | None = flag(
        None,
        "--element",
        help="a label (accessibility label, text or identifier) or a layer id from motion list",
    )
    channel: str | None = flag(
        None,
        "--channel",
        help="analyze: only these, comma separated: cx,cy,w,h,opacity,eff_opacity,sx,sy,rot",
    )
    plot: str | None = flag(
        None,
        "--plot",
        help="analyze: write the largest move (samples and fitted curve) as a PNG here",
    )
    every: int = flag(1, "--every", convert=int, help="timeline: every Kth sample")
    fields: str | None = flag(
        None, "--fields", help="timeline: only these fields (comma separated)"
    )
    top: int = flag(15, "--top", convert=int, help="list: how many elements")
    target_fps: float | None = flag(
        None,
        "--target-fps",
        convert=float,
        help="stutter: the frame rate the app should hold (default: its median tick)",
    )
    layers: int = flag(
        2000,
        "--layers",
        convert=int,
        help="start: at most this many layers per frame (default 2000)",
    )
    frames: int = flag(
        36000,
        "--frames",
        convert=int,
        help="start: stop after this many frames (default 36000)",
    )
    mb: int = flag(
        64,
        "--mb",
        convert=int,
        help="start: ring size in MB (default 64; the newest half-ring is always kept)",
    )
    max_mb: int = flag(512, "--max-mb", convert=int, visibility=Visibility.HIDDEN)


MOTION = Command[MotionArgs, Host, Result](
    name="motion",
    args_type=MotionArgs,
    handler=LazyHandler("observation", "core_only"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="per-element motion: what moved, timelines, curve fits, stutter (the app's per-frame layer export)",
    examples=(
        "frostline motion start",
        "frostline motion stop /tmp/motion",
        'frostline motion analyze /tmp/motion --element "Card" --plot /tmp/curve.png',
        'frostline motion timeline /tmp/motion --element "Card" --fields cx,cy,opacity',
        "frostline motion stutter /tmp/motion",
    ),
    manifest_verbs={
        "motion": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "screen": True,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 300,
                "serve_scope": ["drive"],
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/observation.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": ["motion", "free"],
            "skill": False,
            "not_in_skill": "See the CLI help for this command.",
            "cli_only": "Use code mode for typed device operations.",
        },
        "motion analyze": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "screen": True,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 300,
                "serve_scope": ["drive"],
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/observation.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": ["motion", "free"],
            "skill": False,
            "cli_only": "Use code mode for typed device operations.",
            "not_in_skill": "Reference surface outside the agent quickstart.",
        },
        "motion list": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "screen": True,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 300,
                "serve_scope": ["drive"],
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/observation.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": ["motion", "free"],
            "skill": False,
            "cli_only": "Use code mode for typed device operations.",
            "not_in_skill": "Reference surface outside the agent quickstart.",
        },
        "motion start": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "screen": True,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 300,
                "serve_scope": ["drive"],
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/observation.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": ["motion", "free"],
            "skill": False,
            "cli_only": "Use code mode for typed device operations.",
            "not_in_skill": "Reference surface outside the agent quickstart.",
        },
        "motion status": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "screen": True,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 300,
                "serve_scope": ["drive"],
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/observation.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": ["motion", "free"],
            "skill": False,
            "cli_only": "Use code mode for typed device operations.",
            "not_in_skill": "Reference surface outside the agent quickstart.",
        },
        "motion stop": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "screen": True,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 300,
                "serve_scope": ["drive"],
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/observation.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": ["motion", "free"],
            "skill": False,
            "cli_only": "Use code mode for typed device operations.",
            "not_in_skill": "Reference surface outside the agent quickstart.",
        },
        "motion stutter": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "screen": True,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 300,
                "serve_scope": ["drive"],
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/observation.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": ["motion", "free"],
            "skill": False,
            "cli_only": "Use code mode for typed device operations.",
            "not_in_skill": "Reference surface outside the agent quickstart.",
        },
        "motion timeline": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "screen": True,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 300,
                "serve_scope": ["drive"],
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/observation.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": ["motion", "free"],
            "skill": False,
            "cli_only": "Use code mode for typed device operations.",
            "not_in_skill": "Reference surface outside the agent quickstart.",
        },
    },
)


CAPTURE_COMMANDS = (
    RECORD,
    MOTION,
)


# Conditions


@dataclass(frozen=True, slots=True)
class WaitArgs:
    cond: tuple[str, ...] | None = flag(
        None,
        "--for",
        dest="cond",
        nargs="+",
        required=True,
        metavar="CONDITION",
        help="first-ui | ready | device-gone | cache-ready | background-idle | quiet | run-done NAME | file PATH",
    )
    timeout: float = flag(
        300.0,
        "--timeout",
        convert=float,
        help="wall seconds (default 300); on timeout: exit 5 and the last thing seen",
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
    summary="block until something is true: first-ui, ready, device-gone, cache-ready, background-idle, quiet, run-done NAME, file PATH",
    examples=(
        "frostline wait --for ready --timeout 120",
        "frostline wait --for device-gone",
        "frostline wait --for cache-ready --timeout 1800",
        "frostline wait --for quiet --hold 180 --timeout 1200",
        "frostline wait --for run-done agent-20261117T224057-961439950",
        "frostline wait --for file /var/tmp/out/done.json --timeout 600",
    ),
    manifest_verbs={
        "wait": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "exempt",
                "screen": True,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 300,
                "serve_scope": ["drive"],
                "serve_pinned": {
                    "values": {"--for": ["run-done"]},
                    "unprivileged_values": {"--for": ["file"]},
                },
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/host_reads.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": ["wait", "free"],
            "skill": False,
            "not_in_skill": "See the CLI help for this command.",
            "cli_only": "Use code mode for typed device operations.",
        }
    },
)


@dataclass(frozen=True, slots=True)
class WaitForArgs:
    label: str | None = flag(None, "label")
    gone: bool = flag(
        False,
        "--gone",
        action="store_true",
        help="wait until no visible node has the label",
    )
    contains: bool = flag(False, "--contains", action="store_true")
    exact: bool = flag(
        False,
        "--exact",
        action="store_true",
        help="match the whole label (the default; the opposite of --contains)",
    )
    timeout: float | str = flag(
        10.0,
        "--timeout",
        convert=Converter.DURATION,
        help="app seconds (default 10); wall:S = host seconds",
    )
    fail_if: tuple[str, ...] | None = flag(
        None,
        "--fail-if",
        action="append",
        metavar="LABEL",
        help="stop at once (exit 16) when a visible label contains this, "
        "e.g. the app's error text; repeat for more",
    )
    new: bool = flag(
        False,
        "--new",
        action="store_true",
        help="match only labels added since the last action, excluding typed text",
    )
    include_typed: bool = flag(
        False,
        "--include-typed",
        action="store_true",
        help="allow the input field to match the text just typed",
    )
    appear_within: str | None = flag(
        None,
        "--appear-within",
        help="with --gone, first require the label to appear within this app-time duration",
    )
    ignore_alerts: bool = flag(
        False,
        "--ignore-alerts",
        action="store_true",
        help="keep waiting through alerts and built-in error labels",
    )
    still_for: float | str = flag(
        WAIT_STILL_S,
        "--still-for",
        convert=Converter.DURATION,
        help="opt in: stop after this many app seconds of a still screen with the label absent (default off: wait the timeout)",
    )


WAIT_FOR = Command[WaitForArgs, Host, Result](
    name="wait-for",
    args_type=WaitForArgs,
    handler=LazyHandler("observation", "core_only"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="wait until a label is on screen (or --gone); returns its node",
    examples=(
        'frostline wait-for "Done" --timeout 10',
        'frostline wait-for "Loading" --gone',
    ),
    manifest_verbs={
        "wait-for": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "screen": True,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 300,
                "serve_scope": ["drive"],
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/observation.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": ["wait-for", "free"],
            "skill": True,
            "cli_only": "Use code mode for typed device operations.",
        }
    },
)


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


@dataclass(frozen=True, slots=True)
class WaitStableArgs:
    ms: float | str = flag(
        1000,
        "ms",
        convert=Converter.MILLISECONDS,
        nargs="?",
        help="the frame must stay the same this long: ms of app time (default 1000)",
    )
    timeout: float | str = flag(
        15,
        "--timeout",
        convert=Converter.DURATION,
        help="app seconds (default 15); wall:S = host seconds",
    )
    whole: bool = flag(
        False,
        "--whole",
        action="store_true",
        help="require every pixel, including the status bar, to stay unchanged for MS (unless limited by a region or mask)",
    )
    or_after: float | str | None = flag(
        None,
        "--or-after",
        convert=Converter.DURATION,
        metavar="S",
        help="stop waiting after S app seconds and answer ok with still: false and what is moving (where, how "
        "much of the screen, which labels), instead of failing at --timeout",
    )
    region: tuple[list[int], ...] | None = flag(
        None,
        "--region",
        convert=_rect_arg,
        action="append",
        metavar="X,Y,W,H",
        help="watch only this rectangle, in points (repeatable; counted in screen tiles of about 67 x 64 points)",
    )
    ignore: tuple[list[int], ...] | None = flag(
        None,
        "--ignore",
        convert=_rect_arg,
        action="append",
        metavar="X,Y,W,H",
        help="do not watch this rectangle: a video, a map, a looping animation (repeatable)",
    )
    allow_moving: float | None = flag(
        None,
        "--allow-moving",
        convert=float,
        metavar="PCT",
        help="this share of the screen may keep moving while the rest is still (default %g)"
        % (LOOP_SHARE * 100),
    )


WAIT_STABLE = Command[WaitStableArgs, Host, Result](
    name="wait-stable",
    args_type=WaitStableArgs,
    handler=LazyHandler("observation", "core_only"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    manifest_verbs={
        "wait-stable": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "screen": True,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 300,
                "serve_scope": ["drive"],
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/observation.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": ["wait-stable", "free"],
            "skill": True,
            "cli_only": "Use code mode for typed device operations.",
        }
    },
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
        help=f"app seconds (default {EXPECT_TIMEOUT_S:g}); wall:S = host seconds",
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
    manifest_verbs={
        "expect": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "screen": True,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 300,
                "serve_scope": ["drive"],
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/observation.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": ["expect", "free"],
            "skill": True,
            "cli_only": "Use code mode for typed device operations.",
        }
    },
)


CONDITIONS_COMMANDS = (
    WAIT,
    WAIT_FOR,
    WAIT_STABLE,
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
    code: str | None = flag(None, "-c", dest="code", help="inline script for code mode")
    types: bool = flag(
        False,
        "--types",
        action="store_true",
        help="print the code-mode TypeScript declaration",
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
    summary="run sandboxed JavaScript or TypeScript next to the device (`run -c SCRIPT | -`), or inspect past runs (`run show|list`)",
    description="In a saved check, the app under test is already running. Leave its lifecycle to the caller and omit d.up, d.down, and d.relaunch.",
    examples=(
        "frostline run show --json            the last run of this device",
        "frostline run list",
        "frostline run -c 'console.log(d.look({only: \"buttons\"}))'",
        "frostline run - --timeout 600 --out-tokens 6000 < long-check.ts",
    ),
    manifest_verbs={
        "run": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {"execute": "core"},
            "guard": {
                "device_gate": "exempt",
                "screen": False,
                "shared_box": "member",
                "stdin": True,
                "default_deadline_s": 300,
                "run_owner_check": "_run_arg / list_runs(owner=...)",
                "serve_scope": ["admin"],
            },
            "kit": [
                "frostline.py",
                "frostline_commands/flows.py",
                "frostline_commands/host.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
                "frostline_scrub.py",
            ],
            "policy": ["run", "free"],
            "skill": True,
        },
        "run -": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_run.format_run_human",
            "mcp": {"execute": "core"},
            "guard": {
                "device_gate": "exempt",
                "screen": False,
                "shared_box": "member",
                "stdin": True,
                "default_deadline_s": 300,
                "caller_handler": "run_as_caller",
                "serve_scope": ["admin"],
            },
            "kit": [
                "fl.js",
                "frostline-goru",
                "frostline.py",
                "frostline_artifacts.py",
                "frostline_client_main.py",
                "frostline_code_mode.py",
                "frostline_commands/flows.py",
                "frostline_commands/host.py",
                "frostline_commands/schema.py",
                "frostline_config.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_look.py",
                "frostline_lookdiff.py",
                "frostline_mcpimg.py",
                "frostline_parser.py",
                "frostline_region_record.py",
                "frostline_run.py",
                "frostline_run_policy.py",
                "frostline_run_verbs.py",
                "frostline_scrub.py",
                "frostline_users.py",
                "prelude.js",
            ],
            "policy": ["run", "free"],
            "skill": False,
            "not_in_skill": "Reference surface outside the agent quickstart.",
        },
        "run --types": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_client_main.run_as_caller",
            "mcp": {},
            "guard": {
                "device_gate": "exempt",
                "screen": False,
                "shared_box": "member",
                "stdin": True,
                "default_deadline_s": 300,
                "caller_handler": "run_as_caller",
                "serve_scope": ["admin"],
            },
            "kit": [
                "fl.d.ts",
                "frostline.py",
                "frostline_client_main.py",
                "frostline_commands/flows.py",
                "frostline_commands/host.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
                "frostline_run.py",
                "frostline_run_policy.py",
                "frostline_scrub.py",
                "frostline_users.py",
            ],
            "policy": ["run", "free"],
            "skill": False,
            "cli_only": "This route has no dedicated tool in the current MCP surface.",
            "not_in_skill": "Reference surface outside the agent quickstart.",
        },
        "run -c": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_run.format_run_human",
            "mcp": {"execute": "core"},
            "guard": {
                "device_gate": "exempt",
                "screen": False,
                "shared_box": "member",
                "stdin": True,
                "default_deadline_s": 300,
                "caller_handler": "run_as_caller",
                "serve_scope": ["admin"],
            },
            "kit": [
                "fl.js",
                "frostline-goru",
                "frostline.py",
                "frostline_artifacts.py",
                "frostline_client_main.py",
                "frostline_code_mode.py",
                "frostline_commands/flows.py",
                "frostline_commands/host.py",
                "frostline_commands/schema.py",
                "frostline_config.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_look.py",
                "frostline_lookdiff.py",
                "frostline_mcpimg.py",
                "frostline_parser.py",
                "frostline_region_record.py",
                "frostline_run.py",
                "frostline_run_policy.py",
                "frostline_run_verbs.py",
                "frostline_scrub.py",
                "frostline_users.py",
                "prelude.js",
            ],
            "policy": ["run", "free"],
            "skill": False,
            "not_in_skill": "Reference surface outside the agent quickstart.",
        },
        "run list": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "exempt",
                "screen": False,
                "shared_box": "member",
                "stdin": True,
                "default_deadline_s": 300,
                "run_owner_check": "_run_arg / list_runs(owner=...)",
                "serve_scope": ["admin"],
            },
            "kit": [
                "frostline.py",
                "frostline_commands/flows.py",
                "frostline_commands/host.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
                "frostline_scrub.py",
            ],
            "policy": ["run", "free"],
            "skill": False,
            "cli_only": "Use code mode for typed device operations.",
            "not_in_skill": "Reference surface outside the agent quickstart.",
        },
        "run show": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:run app_exit/fallback",
            "mcp": {},
            "guard": {
                "device_gate": "exempt",
                "screen": False,
                "shared_box": "member",
                "stdin": True,
                "default_deadline_s": 300,
                "run_owner_check": "_run_arg / list_runs(owner=...)",
                "serve_scope": ["admin"],
            },
            "kit": [
                "frostline.py",
                "frostline_commands/flows.py",
                "frostline_commands/host.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
                "frostline_scrub.py",
            ],
            "policy": ["run", "free"],
            "skill": False,
            "not_in_skill": "See the CLI help for this command.",
            "cli_only": "Use code mode for typed device operations.",
        },
    },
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
    manifest_verbs={
        "_read-run": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "screen": False,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 300,
                "serve_scope": [],
            },
            "kit": [
                "frostline.py",
                "frostline_commands/flows.py",
                "frostline_commands/host.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": None,
            "skill": False,
            "cli_only": "This route has no dedicated tool in the current MCP surface.",
            "not_in_skill": "Reference surface outside the agent quickstart.",
        }
    },
)


@dataclass(frozen=True, slots=True)
class FlowArgs:
    file: str | None = flag(
        None,
        "file",
        help="a scoreboard flow (.json steps; run by the scoreboard next to it, see docs/agent/SKILL.md) or a Maestro subset flow (.yaml)",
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
        help="added app name or authorized .app path; YAML cold launch requires this unless a lab default is configured (appId asserts identity)",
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
    owner_force: bool = False
    _member_app_snapshot: str | None = None
    _installed_apps: tuple[str, ...] = ()


FLOW = Command[FlowArgs, Host, Result](
    name="flow",
    args_type=FlowArgs,
    handler=LazyHandler("flows", "flow"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="run a flow: a scoreboard flow (.json, the canonical format) or a Maestro subset (.yaml)",
    examples=(
        'frostline flow flows/enteauth.json --app "Ente Auth"     its fixtures up, the app up, steps, down',
        "frostline flow flows/enteauth.json --live            the app that is up now (no up/down)",
        'frostline flow flows/x.json --app X --secrets s.json   values for {"secret": "FIXTURE.KEY"} steps (stdin: -)',
        "frostline flow flows/x.json --dry-run                check the file only",
        "frostline flow login.yaml                            a Maestro subset flow on the live session",
    ),
    manifest_verbs={
        "flow": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "screen": True,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": None,
                "serve_scope": ["drive"],
            },
            "kit": [
                "frostline.py",
                "frostline_commands/flows.py",
                "frostline_commands/host.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_maestro.py",
                "frostline_parser.py",
            ],
            "policy": ["flow", "busy"],
            "skill": True,
            "cli_only": "Use code mode for typed device operations.",
        }
    },
)


FLOWS_COMMANDS = (RUN, READ_RUN, FLOW)


# Host Reads


@dataclass(frozen=True, slots=True)
class AppsArgs:
    """This command has no command-specific options."""


APPS = Command[AppsArgs, Host, Result](
    name="apps",
    args_type=AppsArgs,
    handler=LazyHandler("host_reads", "served_by_core"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="list installed apps",
    examples=("frostline apps", "frostline apps --json"),
    manifest_routes={
        "apps": {"cli": ["apps"], "scope": ["drive", "install"], "pos": [], "flags": {}}
    },
    manifest_verbs={
        "apps": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "exempt",
                "screen": False,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 30,
                "serve_scope": ["drive", "install"],
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/host_reads.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": ["apps", "free"],
            "skill": False,
            "cli_only": "Use code mode for typed device operations.",
            "not_in_skill": "Reference surface outside the agent quickstart.",
        }
    },
)


@dataclass(frozen=True, slots=True)
class PsArgs:
    """This command has no command-specific options."""


PS = Command[PsArgs, Host, Result](
    name="ps",
    args_type=PsArgs,
    handler=LazyHandler("host_reads", "served_by_core"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="what is up on this box: devices, whose, how old, time left, and processes left over from ended sessions",
    examples=(
        "frostline ps --json",
        "frostline down --all --wait   (stop your devices and check nothing is left)",
    ),
    manifest_routes={"ps": {"cli": ["ps"], "scope": "drive", "pos": [], "flags": {}}},
    manifest_verbs={
        "ps": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "exempt",
                "screen": False,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 300,
                "serve_scope": ["drive"],
                "serve_pinned": {"refuse": True},
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/host_reads.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": ["ps", "free"],
            "skill": False,
            "not_in_skill": "See the CLI help for this command.",
            "cli_only": "Use code mode for typed device operations.",
        }
    },
)


@dataclass(frozen=True, slots=True)
class VersionArgs:
    """This command has no command-specific options."""


_VR = {"cli": ["version"], "scope": ["drive", "install"], "pos": [], "flags": {}}
VERSION = Command[VersionArgs, Host, Result](
    name="version",
    args_type=VersionArgs,
    handler=LazyHandler("host_reads", "served_by_core"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="the kit's release, its pins, and where the source of its GPL-licensed parts is",
    examples=("frostline version --json",),
    manifest_routes={"version": _VR},
    manifest_verbs={
        "version": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "exempt",
                "screen": False,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 300,
                "serve_scope": ["drive", "install"],
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/host_reads.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": ["version", "free"],
            "skill": False,
            "not_in_skill": "Reference surface outside the agent quickstart.",
            "cli_only": "This route has no dedicated tool in the current MCP surface.",
        }
    },
)


@dataclass(frozen=True, slots=True)
class DevicesArgs:
    action: str | None = flag(
        None,
        "action",
        nargs="?",
        choices=("types",),
        help="types: list the supported device types and screen sizes",
    )
    all: bool = flag(
        False,
        "--all",
        action="store_true",
        help="also ended and failed sessions and the runtime's own background device",
    )


DEVICES = Command[DevicesArgs, Host, Result](
    name="devices",
    args_type=DevicesArgs,
    handler=LazyHandler("host_reads", "served_by_core"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE, Route.CODE_MODE)),
    summary="the devices on this host in use: session, state, CPU budget (lab 4 L4-0097); --all adds ended ones; `devices types` lists screen sizes",
    code_mode=CodeMode(
        ((),),
        "FrostlineResult & { devices: { device?: string | null; state?: string; app?: string; profile?: string }[]; truncated: boolean }",
        doc="List up to 64 devices visible to this account.",
    ),
    manifest_routes={
        "devices": {"cli": ["devices"], "scope": "drive", "pos": [], "flags": {}}
    },
    manifest_verbs={
        "devices": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "exempt",
                "screen": False,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 30,
                "serve_scope": ["drive"],
                "serve_pinned": {"refuse": True},
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/host_reads.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": ["devices", "free"],
            "skill": False,
            "not_in_skill": "See the CLI help for this command.",
            "cli_only": "Use code mode for typed device operations.",
        }
    },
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
        help="beyond the age rule, also take the oldest of the remaining records until this many GB would be free (never the newest --keep of a folder, a record under 15 minutes old, a pinned or a live run); `records` in the result says what each folder holds",
        convert=float,
    )


GC = Command[GcArgs, Host, Result](
    name="gc",
    args_type=GcArgs,
    handler=LazyHandler("host_reads", "gc"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="what Frostline keeps on disk that can go (old run and launch records), how much it frees, what each record folder holds, free space against the floor; removes only with --yes, never a pinned or live run",
    examples=(
        "frostline gc --dry-run",
        "frostline gc --dry-run --older-than 24 --keep 5",
        "frostline gc --yes",
        "frostline gc --dry-run --free-to 60   (the oldest records first until 60 GB are free)",
        "touch RUN/PINNED   (keep a run for good; names also in STATE/gc-pins.json or FROSTLINE_GC_PIN)",
    ),
    manifest_verbs={
        "gc": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.RENDER.gc.r_gc",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "screen": False,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 300,
                "serve_scope": ["admin"],
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/host_reads.py",
                "frostline_commands/schema.py",
                "frostline_config.py",
                "frostline_core.py",
                "frostline_gc.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
                "frostline_users.py",
            ],
            "policy": ["gc", "plan"],
            "skill": False,
            "not_in_skill": "See the CLI help for this command.",
            "cli_only": "Use code mode for typed device operations.",
        }
    },
)


@dataclass(frozen=True, slots=True)
class DoctorArgs:
    run: str | None = flag(None, "run", nargs="?")
    host: bool = flag(
        False,
        "--host",
        action="store_true",
        help="check this machine even when a launch could be explained",
    )
    last: bool = flag(
        False,
        "--last",
        action="store_true",
        help="explain the last launch even if it ended normally",
    )
    bisect: bool = flag(
        False,
        "--bisect",
        action="store_true",
        help="after a failed launch: find which option it was by launching Settings, the app with default options, then one option at a time (each launch is ended again; needs the device free)",
    )
    max_launches: int = flag(
        8,
        "--max-launches",
        help="with --bisect: stop after this many launches (default 8)",
        convert=int,
    )
    stdout: bool = flag(False, "--stdout", action="store_true")


DOCTOR = Command[DoctorArgs, Host, Result](
    name="doctor",
    args_type=DoctorArgs,
    handler=LazyHandler("host_reads", "served_by_core"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    examples=(
        "frostline doctor            check this machine (no app running) or explain the last launch",
        "frostline doctor RUN_DIR",
    ),
    manifest_routes={
        "doctor": {
            "cli": ["doctor", "--stdout"],
            "scope": "drive",
            "pos": ["RUN"],
            "flags": {"--last": "F", "--out": "PO", "--host": "F", "--bundle": "F"},
            "writes": False,
            "admin_flags": {"--bisect": "F", "--max-launches": "N:8"},
            "writes_flags": ["--bundle"],
        }
    },
    manifest_verbs={
        "doctor": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "screen": False,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 300,
                "serve_scope": ["drive"],
                "serve_pinned": {"refuse": True},
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/host_reads.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": ["doctor", "free"],
            "skill": True,
            "cli_only": "Use code mode for typed device operations.",
        }
    },
)


HOST_READS_COMMANDS = (APPS, PS, VERSION, DEVICES, GC, DOCTOR)


# Input


CURVES = {"linear": "linear", "ease": "ease-in-out", "pan": "ease-out"}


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


ROTATE = Command[RotateArgs, Host, Result](
    name="rotate",
    args_type=RotateArgs,
    handler=LazyHandler("input", "rotate"),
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
                "screen": True,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 60,
                "serve_scope": ["drive"],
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


PINCH = Command[PinchArgs, Host, Result](
    name="pinch",
    args_type=PinchArgs,
    handler=LazyHandler("input", "pinch"),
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
                "screen": True,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 60,
                "serve_scope": ["drive"],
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
        "long press; this keeps the resting start (for a long press then drag use --hold)",
    )
    hold: str | None = flag(
        None,
        "--hold",
        metavar="DUR",
        help="drag after a hold: keep the finger still at X1 Y1 this long first (800ms, 20s of app time), then move over the swipe's duration",
    )
    after: str | None = flag(
        None,
        "--after",
        metavar="DUR",
        help="with --hold: keep the finger at X2 Y2 this long before lifting",
    )


SWIPE = Command[SwipeArgs, Host, Result](
    name="swipe",
    args_type=SwipeArgs,
    handler=LazyHandler("input", "core_only"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE, Route.CODE_MODE)),
    examples=(
        "frostline swipe 200 700 200 200   (scroll down)",
        "frostline swipe 105 165 186 110 500 --hold 300ms --after 15s   (hold, drag, then keep it there)",
    ),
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
                "--hold": "W",
                "--after": "W",
            },
        }
    },
    manifest_verbs={
        "swipe": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "screen": True,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 60,
                "serve_scope": ["drive"],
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


TYPE = Command[TypeArgs, Host, Result](
    name="type",
    args_type=TypeArgs,
    handler=LazyHandler("input", "core_only"),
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
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "screen": True,
                "shared_box": "member",
                "stdin": False,
                "stdin_when": {"secret": True},
                "default_deadline_s": 120,
                "serve_scope": ["drive"],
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
            "policy": ["type", "free"],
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


KEY = Command[KeyArgs, Host, Result](
    name="key",
    args_type=KeyArgs,
    handler=LazyHandler("input", "core_only"),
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
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "screen": True,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 60,
                "serve_scope": ["drive"],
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


TAP_LABEL = Command[TapLabelArgs, Host, Result](
    name="tap-label",
    args_type=TapLabelArgs,
    handler=LazyHandler("input", "core_only"),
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
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "screen": True,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 60,
                "serve_scope": ["drive"],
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
            "policy": ["tap-label", "free"],
            "skill": True,
            "cli_only": "Use code mode for typed device operations.",
        }
    },
)


@dataclass(frozen=True, slots=True)
class BackArgs:
    timeout: int | float = flag(15, "--timeout", convert=float)


BACK = Command[BackArgs, Host, Result](
    name="back",
    args_type=BackArgs,
    handler=LazyHandler("input", "core_only"),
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
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "screen": True,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 300,
                "serve_scope": ["drive"],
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
            "skill": True,
            "cli_only": "Use code mode for typed device operations.",
        }
    },
)


INPUT_COMMANDS = (ROTATE, PINCH, SWIPE, TYPE, KEY, TAP_LABEL, BACK)


# Lifecycle


@dataclass(frozen=True, slots=True)
class AddArgs:
    source: str | None = flag(
        None,
        "source",
        help="MyApp.app, or a .zip/.tar.gz holding one (an arm64 iOS simulator build)",
    )
    name: str | None = flag(
        None, "--name", help="the name to launch it by (default: the .app name)"
    )
    no_warm: bool = flag(
        False, "--no-warm", action="store_true", help="skip the warm-up launch"
    )
    replace: bool = flag(
        True, "--replace", visibility=Visibility.HIDDEN, action="store_true"
    )
    resources_only: bool = flag(
        False, "--resources-only", visibility=Visibility.HIDDEN, action="store_true"
    )
    force: bool = flag(
        False,
        "--force",
        action="store_true",
        help="copy it again even when this build is already added unchanged",
    )
    shared: bool = flag(
        False,
        "--shared",
        action="store_true",
        help="multi-user box: add it for everyone (default: under your name, you/NAME)",
    )
    source_sig: str | None = flag(None, "--source-sig", visibility=Visibility.HIDDEN)
    from_name: str | None = flag(None, "--from-name", visibility=Visibility.HIDDEN)
    owner_force: bool = False


ADD = Command[AddArgs, Host, Result](
    name="add",
    args_type=AddArgs,
    handler=LazyHandler("host_reads", "served_by_core"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="install a simulator build (once per build)",
    examples=(
        "frostline add MyApp.app",
        "frostline add ~/Downloads/MyApp.zip",
        "frostline add build.tar.gz --name MyApp",
        "frostline add MyApp.app --no-warm      skip the first launch (it does the app's one-time work)",
    ),
    manifest_verbs={
        "add": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "exempt",
                "screen": False,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": None,
                "serve_scope": ["install"],
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/host_reads.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": ["add", "plan"],
            "skill": True,
            "cli_only": "Use code mode for typed device operations.",
        }
    },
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
    name="remove",
    args_type=RemoveArgs,
    handler=LazyHandler("host_reads", "served_by_core"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="remove an added app (its copy; its saved data stays: frostline data clear)",
    examples=(
        "frostline remove MyApp",
        "frostline remove alice/MyApp --force   (an admin, another member's app)",
    ),
    manifest_verbs={
        "remove": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "exempt",
                "screen": False,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 120,
                "serve_scope": ["install"],
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/host_reads.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": ["remove", "plan"],
            "skill": False,
            "cli_only": "This route has no dedicated tool in the current MCP surface.",
            "not_in_skill": "Reference surface outside the agent quickstart.",
        }
    },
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
    name="push-file",
    args_type=PushFileArgs,
    handler=LazyHandler("host_reads", "served_by_core"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="put a file or folder into an app's home on this device (its Documents by default)",
    examples=(
        "frostline push-file KeePassium vault.kdbx                Documents/vault.kdbx (On My iPhone > KeePassium)",
        "frostline push-file Delta game.nes --to files             On My iPhone (the document picker lists it)",
        'frostline push-file MyApp seed.json "Library/Application Support/seed.json" --to home',
    ),
    manifest_verbs={
        "push-file": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "screen": True,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 600,
                "serve_scope": ["install"],
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/host_reads.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": ["push-file", "free"],
            "skill": True,
            "cli_only": "Use code mode for typed device operations.",
        }
    },
)


@dataclass(frozen=True, slots=True)
class DataArgs:
    action: str | None = flag(None, "action", choices=["list", "clear"])
    target: str | None = flag(
        None,
        "target",
        nargs="?",
        help="clear: the app (added name, bundle id or .app path)",
    )
    all: bool = flag(
        False,
        "--all",
        action="store_true",
        help="clear: every app's data on this device",
    )
    keychain: bool = flag(
        False,
        "--keychain",
        action="store_true",
        help="clear: also delete the app's keychain items (the default)",
    )
    keep_keychain: bool = flag(
        False,
        "--keep-keychain",
        action="store_true",
        help="clear: keep the app's keychain items (as a Mac simulator reinstall does)",
    )
    force: bool = flag(
        False,
        "--force",
        action="store_true",
        help="clear: also delete a group container another installed app on this "
        "device uses (default: keep it, warn)",
    )


DATA = Command[DataArgs, Host, Result](
    name="data",
    args_type=DataArgs,
    handler=LazyHandler("host_reads", "served_by_core"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="the apps' saved data (kept across down/up, as on the simulator): list or erase",
    examples=(
        "frostline data list",
        'frostline data clear "Ice Cubes"     erase one app\'s data on this device',
        "frostline --device d2 data clear --all",
    ),
    manifest_verbs={
        "data": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "screen": True,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 120,
                "serve_scope": ["install"],
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/host_reads.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": ["data", "free"],
            "skill": False,
            "not_in_skill": "See the CLI help for this command.",
            "cli_only": "This route has no dedicated tool in the current MCP surface.",
        },
        "data clear": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "screen": True,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 120,
                "serve_scope": ["install"],
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/host_reads.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": ["data", "free"],
            "skill": False,
            "not_in_skill": "See the CLI help for this command.",
            "cli_only": "This route has no dedicated tool in the current MCP surface.",
        },
        "data list": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "exempt",
                "screen": True,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 120,
                "serve_scope": ["install"],
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/host_reads.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": ["data", "free"],
            "skill": False,
            "cli_only": "This route has no dedicated tool in the current MCP surface.",
            "not_in_skill": "Reference surface outside the agent quickstart.",
        },
    },
)


@dataclass(frozen=True, slots=True)
class DownArgs:
    timeout: float = flag(240, "--timeout", convert=float)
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
        "frostline down --all --wait   (every device of yours, and check that nothing is left)",
    ),
    manifest_verbs={
        "down": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "screen": True,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 300,
                "serve_scope": ["drive"],
                "serve_pinned": {"flags": ["--all", "--session"]},
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/host_reads.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": ["down", "late"],
            "skill": False,
            "not_in_skill": "See the CLI help for this command.",
            "cli_only": "Use code mode for typed device operations.",
        }
    },
)


@dataclass(frozen=True, slots=True)
class RelaunchArgs:
    timeout: float = flag(120, "--timeout", convert=float)
    clear_state: bool = flag(
        False,
        "--clear-state",
        action="store_true",
        help="start from the launch-time app data (Maestro clearState)",
    )
    keychain: bool = flag(
        False,
        "--keychain",
        action="store_true",
        help="with --clear-state: also delete the app's keychain items (the default)",
    )
    keep_keychain: bool = flag(
        False,
        "--keep-keychain",
        action="store_true",
        help="with --clear-state: keep the app's keychain items",
    )
    force: bool = flag(
        False,
        "--force",
        action="store_true",
        help="with --clear-state: also delete a group container another installed app "
        "on this device uses (default: keep it, warn)",
    )
    reset: tuple[str, ...] | None = flag(
        None,
        "--reset",
        action="append",
        help="canon4.8: reset this application-home path (relative to /Users/runner) "
        "to the launch-time seed; repeatable",
    )
    state_from: str | None = flag(
        None,
        "--state-from",
        help="canon4.8 lab bisect: start the next generation from this tree (a directory under the run)",
    )
    keep_all_state: bool = flag(
        False,
        "--keep-all-state",
        action="store_true",
        help="canon4.8: do not apply the default resets",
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
    app_only: bool = flag(
        False,
        "--app-only",
        action="store_true",
        help="keep the device's display and system services running; restart only the app process (same bundle id, Info.plist and entitlements; refused, with the reason, when the "
        "build needs a full relaunch)",
    )
    _member_app_snapshot: str | None = None
    _installed_apps: tuple[str, ...] = ()
    _core_registry_app: str | None = None
    # the global --deadline (no flag of its own): relaunch plans its waits inside the caller's limit (REVIEW-1586 B3)
    deadline: float | None = None


RELAUNCH = Command[RelaunchArgs, Host, Result](
    name="relaunch",
    args_type=RelaunchArgs,
    handler=LazyHandler("host_reads", "served_by_core"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    manifest_verbs={
        "relaunch": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "screen": True,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 300,
                "serve_scope": ["drive"],
                "serve_pinned": {"flags": ["--state-from"]},
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/host_reads.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": ["relaunch", "free"],
            "skill": False,
            "not_in_skill": "See the CLI help for this command.",
            "cli_only": "Use code mode for typed device operations.",
        }
    },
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
    test_timeout: int = flag(
        0,
        "--test-timeout",
        convert=int,
        help="XCTest per-test execution allowance (FROSTLINE_XCT_TIMEOUT; 0 = off)",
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
        help="device screen size and identity (as frostline up --device-type; list: frostline devices types)",
    )
    same_path: tuple[str, ...] = flag(
        (),
        "--same-path",
        action="append",
        metavar="HOST[=GUEST]",
        help="lab 3 v58: also show this host directory at its own path inside the device (e.g. the project source a test reads)",
    )
    no_same_path: bool = flag(
        False, "--no-same-path", action="store_true", help="lab 3 v58: no identity maps"
    )
    list: bool = flag(
        False,
        "--list",
        action="store_true",
        help="lab 2 C155: print the bundle's test identifiers (Class/method) and the ones "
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
        help="CPU budget: auto (devices: a fair block of the host CPUs; live devices are re-split), share "
        "(shared CPUs, pools sized to the fair share), all, a list like 0-2,5, or a count N (N dedicated CPUs, never "
        "re-split: use it for motion and timing reviews). The JSON states the budget as app_cpus",
    )
    slots: int | None = flag(
        None,
        "--slots",
        convert=int,
        choices=range(1, 65),
        metavar="N",
        help="with --cpus auto: split the host into at least N blocks (default: live devices + 1; FROSTLINE_DEVICE_SLOTS)",
    )


TEST = Command[TestArgs, Host, Result](
    name="test",
    args_type=TestArgs,
    handler=LazyHandler("host_reads", "served_by_core"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="canon4.9: run an XCTest bundle (JUnit XML + summary)",
    manifest_verbs={
        "test": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "screen": True,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": None,
                "serve_scope": ["admin"],
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/host_reads.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": ["test", "busy"],
            "skill": False,
            "not_in_skill": "See the CLI help for this command.",
            "cli_only": "Use code mode for typed device operations.",
        },
        "test --headless": {
            "parser": "frostline_exec.test_main",
            "json": "local",
            "human": "frostline_exec.test_main",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "screen": True,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": None,
                "serve_scope": ["admin"],
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/host_reads.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_exec.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": ["test", "busy"],
            "skill": False,
            "cli_only": "This route has no dedicated tool in the current MCP surface.",
            "not_in_skill": "Reference surface outside the agent quickstart.",
        },
    },
)


LIFECYCLE_COMMANDS = (
    ADD,
    REMOVE,
    PUSH_FILE,
    DATA,
    DOWN,
    RELAUNCH,
    TEST,
)


# Logs


@dataclass(frozen=True, slots=True)
class LogsArgs:
    js: bool = flag(False, "--js", group="source", action="store_true")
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
        None, "--since", convert=float, help="js only: the last S seconds"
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
    level: str | None = flag(
        None,
        "--level",
        choices=["trace", "info", "warn", "error", "fatal"],
        help="js only: this level and above (L4-0170; errors an app error boundary caught are error)",
    )


LOGS = Command[LogsArgs, Host, Result](
    name="logs",
    args_type=LogsArgs,
    handler=LazyHandler("observation", "core_only"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    examples=("frostline logs --native --tail 40", "frostline logs --grep Error"),
    manifest_verbs={
        "logs": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "screen": False,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 60,
                "serve_scope": ["drive"],
                "serve_pinned": {
                    "flags": ["--all", "--run", "--launcher", "--service"]
                },
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/observation.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": ["logs", "free"],
            "skill": True,
            "cli_only": "Use code mode for typed device operations.",
        }
    },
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
    manifest_verbs={
        "autopsy": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "screen": True,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 30,
                "serve_scope": ["drive"],
                "serve_pinned": {"flags": ["--run"]},
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/observation.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": ["autopsy", "free"],
            "skill": True,
            "cli_only": "The CLI reads a retained run and returns forensic evidence.",
        }
    },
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
    manifest_verbs={
        "report": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "screen": True,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 600,
                "serve_scope": ["drive"],
                "serve_pinned": {"refuse": True},
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/observation.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": ["report", "free"],
            "skill": True,
            "cli_only": "Use code mode for typed device operations.",
        }
    },
)


REPORT_COMMANDS = (REPORT,)


# Observation


OBSERVATION_COMMANDS = (
    SCREENSHOT,
    STATS,
    LOOK,
    UI_TREE,
    SHOT,
    BLOB,
    OWNER,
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
    manifest_routes={
        "status": {"cli": ["status"], "scope": "drive", "pos": [], "flags": {}}
    },
    manifest_verbs={
        "status": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "screen": False,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 30,
                "serve_scope": ["drive"],
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/host_reads.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": ["status", "free"],
            "skill": True,
            "cli_only": "Use code mode for typed device operations.",
        }
    },
)


# Up


@dataclass(frozen=True, slots=True)
class UpArgs:
    target: str | None = flag(
        None,
        "target",
        nargs="?",
        help='an added app by name (frostline apps), "settings", or a .app path',
    )
    name: str | None = flag(
        None,
        "--name",
        help="session name ([0-9A-Za-z.-]+); default agent-<UTC time>",
        visibility=Visibility.ADVANCED,
    )
    minutes: int = flag(
        23,
        "--minutes",
        metavar="N",
        help="how long the session may live, in HOST (wall-clock) minutes whatever --time-scale is: any whole number 1..1440 (default 23; `frostline status` shows remaining_s). The app's clock runs at 1/N of that: --minutes 240 --time-scale 6 is 40 app minutes. For A app minutes ask --minutes A x N",
        convert=Converter.MINUTES,
    )
    no_recipe: bool = flag(
        False,
        "--no-recipe",
        action="store_true",
        help="do not replay the options of this app's last launch that worked (frostline apps shows them)",
        visibility=Visibility.ADVANCED,
    )
    variant: str = flag(
        "",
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
    time_scale: int = flag(
        1,
        "--time-scale",
        metavar="N",
        help="run the device clocks at 1/N (2..1000): a slow renderer completes every frame; timings report wall and app time",
        convert=int,
    )
    frame_rate: str | None = flag(
        None,
        "--frame-rate",
        choices=("adaptive", "fixed"),
        help="adaptive: the display drops to 30 Hz while this device's CPUs are oversubscribed and returns to 60 Hz when they are not (`status` shows it; `record` holds 60 Hz); fixed: always 60 Hz. Default: fixed unless FROSTLINE_ADAPTIVE_RATE=1",
    )
    scale: int | None = flag(
        None,
        "--scale",
        choices=(1, 2, 3),
        help="the screen scale the app sees (default: 3 = @3x, e.g. 1206x2622 px on iPhone 17, as on Apple's simulator, and 1 for apps that draw their whole screen on the GPU: Flutter, Compose Multiplatform, games, SpriteKit/GLKit/OpenGLES; --scale 1 opts out); taps, ui-tree, screenshots and recordings stay in the device's points",
        convert=int,
    )
    device_type: str | None = flag(
        None,
        "--device-type",
        metavar="NAME",
        help='device screen size and identity: an id (iphone-16, iphone-17, iphone-air, iphone-16-plus, iphone-17-pro-max), a model name ("iPhone 16 Pro"), or WxH (393x852); default: iphone-17 (402x874). List: frostline devices types',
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
        help="one more launch argument: the secret NAME's value, in order with --app-arg (repeatable; unavailable to team members, use --secret-env; visible to other local processes)",
    )
    appearance: str | None = flag(
        None, "--appearance", choices=("light", "dark"), help="light or dark mode"
    )
    posture: str | None = flag(
        None,
        "--posture",
        choices=("closed", "half", "open"),
        help="foldable posture at launch (iOS 27.1+ runtimes): half grants a division scene region (UIView reservedRegions(kind: .division)); change it live with `frostline posture`",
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
        help="a tidy status bar: 9:41, full bars, full battery",
    )
    status_bar_time: str | None = flag(
        None,
        "--status-bar-time",
        metavar="H:MM",
        help=H.STATUS_BAR_TIME_HELP,
        convert=H.status_bar_time,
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
    auto_allow_alerts: bool = flag(
        False,
        "--auto-allow-alerts",
        action="store_true",
        help="answer permission alerts with Allow at once (CI); default: they appear and wait for a tap, as on the Mac",
    )
    doctor: bool = flag(
        False,
        "--doctor",
        action="store_true",
        help="record extra diagnostics; frostline down writes a report",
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
        metavar="SNAPSHOT_OR_DEVICE",
        help="start with a named app-data snapshot or clone the app data from another stopped device of yours",
    )
    from_limit_mib: int | None = flag(
        None,
        "--from-limit-mib",
        metavar="N",
        help="with --from: refuse a copy above N MiB (default 2048)",
        convert=int,
    )
    label: str | None = flag(
        None,
        "--label",
        metavar="NAME",
        help="a name shown beside the device name in devices and status, for this session only (it never selects a device)",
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
        help="erase this app's saved data on this device first (a fresh install; it also forgets the services frostline learned for the app); by default an app finds the data it saved in its last session, as on the simulator",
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
        help="CPU budget: auto (devices: a fair block of the host CPUs; live devices are re-split), share (shared CPUs, pools sized to the fair share), all, a list like 0-2,5, or a count N (N dedicated CPUs, never re-split: use it for motion and timing reviews). The JSON states the budget as app_cpus",
    )
    slots: int | None = flag(
        None,
        "--slots",
        choices=range(1, 65),
        metavar="N",
        help="with --cpus auto: split the host into at least N blocks (default: live devices + 1; FROSTLINE_DEVICE_SLOTS)",
        convert=int,
    )
    dev_overlay: str | None = None
    owner_force: bool = False
    _member_app_snapshot: str | None = None
    _installed_apps: tuple[str, ...] = ()
    _core_registry_app: str | None = None


UP = Command[UpArgs, Host, Result](
    name="up",
    args_type=UpArgs,
    handler=LazyHandler("up", "run"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE, Route.CODE_MODE)),
    summary='launch an app and wait for its first screen. Each agent passes its own --device NAME: agents that omit it share the device "default"',
    description="Launch an app. The result includes wall seconds for preparation, device boot, app install, launch, first frame and settling, plus this launch’s cache admission. Unknown phases are null.",
    examples=(
        'frostline up "Ice Cubes"            an added app, by name',
        "frostline up settings                iOS Settings (no app needed)",
        "frostline up --app /path/to/MyApp.app",
        "frostline up MyApp --appearance dark",
        "frostline up MyApp --json    (agents: one JSON object)",
        "frostline up --help-all           every option, including diagnostics",
    ),
    manifest_routes={
        "up": {
            "cli": ["up"],
            "scope": "drive",
            "pos": ["APP"],
            "flags": {
                "--no-recipe": "F",
                "--name": "W",
                "--minutes": "N",
                "--timeout": "N",
                "--time-scale": "N",
                "--ui-timeout": "N",
                "--appearance": "W",
                "--language": "W",
                "--locale": "W",
                "--status-bar-941": "F",
                "--status-bar-time": "W",
                "--auto-allow-alerts": "F",
                "--doctor": "F",
                "--clear-state": "F",
                "--keychain": "F",
                "--keep-keychain": "F",
                "--location": "W",
                "--dev": "F",
                "--no-wait": "F",
                "--app": "PI",
                "--app-arg": "L+",
                "--scale": "N:3",
                "--slots": "N:64",
                "--cpus": "N:64",
                "--timezone": "W",
                "--secrets": "PI",
                "--secret-env": "T+",
                "--secret-arg": "W+",
            },
            "writes": True,
            "admin_flags": {
                "--from": "W",
                "--take-over-data": "F",
                "--variant": "W",
                "--from-limit-mib": "N:2048",
            },
        }
    },
    manifest_verbs={
        "up": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "screen": True,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 300,
                "serve_scope": ["drive"],
                "serve_pinned": {"flags": ["--from", "--take-over-data"]},
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/schema.py",
                "frostline_commands/up.py",
                "frostline_commands/up_effects.py",
                "frostline_commands/up_plan.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_labels.py",
                "frostline_overlay.py",
                "frostline_parser.py",
                "frostline_stats.py",
            ],
            "policy": ["up", "busy"],
            "skill": True,
            "cli_only": "Use code mode for typed device operations.",
        }
    },
    code_mode=CodeMode(
        args=(
            (
                ("app", "string"),
                ("minutes?", "number"),
                ("appearance?", '"light" | "dark"'),
            ),
        ),
        reply="FrostlineResult & { state?: string; session?: string; ready_by?: string }",
        doc="Launch an added app on the selected device. Minutes must be an integer between 1 and 1440.",
    ),
)
