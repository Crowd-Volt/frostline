"""Assemble the CLI grammar and normalize public help."""

import argparse
import re
from collections.abc import Callable, Iterable
from typing import TypedDict, cast

import frostline_cliux as CU
import frostline_guard as G
from frostline_commands.defaults import EXPECT_TIMEOUT_S, TEAM_CACHE_WARM_TIMEOUT_S

_REGISTERED_NAMES = {
    "DO_COMMAND": "do",
    "READ_RUN": "_read-run",
    "SHOT": "_shot",
    "BLOB": "_blob",
    "EVIDENCE": "_evidence",
}


class Examples(TypedDict):
    formatter_class: type[argparse.RawDescriptionHelpFormatter]
    epilog: str


def build_parser(
    parser_type: type[argparse.ArgumentParser],
    description: str,
    register: Callable[..., argparse.ArgumentParser],
    advanced_help: Callable[[str], str],
    duration: Callable[[str], float | str],
    add_input_options: Callable[[dict[str, argparse.ArgumentParser]], None],
    push_places: Iterable[str],
    *,
    command: str | None = None,
) -> argparse.ArgumentParser:
    p = parser_type(
        prog="frostline",
        allow_abbrev=False,
        description=description,
        epilog="also: frostline setup [--status|--verify|--derive|--xctest-platform DIR] (the iOS runtime, once); "
        "frostline mcp (the tools over MCP stdio); frostline skill (the agent cheat sheet, docs/agent/SKILL.md). See docs/ALPHA-QUICKSTART.md.",
    )
    p.add_argument(
        "--dev-overlay",
        metavar="DIR",
        help="local developer host only: provider artifacts for up (docs/DEV-OVERLAY.md)",
    )
    sub = p.add_subparsers(dest="cmd", required=True, parser_class=parser_type)

    def ex(*lines: str) -> Examples:
        return {
            "formatter_class": argparse.RawDescriptionHelpFormatter,
            "epilog": "examples:\n" + "\n".join("  " + line for line in lines),
        }

    def wanted(*names: str) -> bool:
        return command is None or command in names

    def registered(
        symbol: str,
        *,
        name: str | None = None,
        examples: tuple[str, ...] | None = None,
    ) -> None:
        if command is not None and command != (
            name or _REGISTERED_NAMES.get(symbol, symbol.lower().replace("_", "-"))
        ):
            return
        if symbol in (
            "SCREENSHOT",
            "LOOK",
            "TAP",
            "STATS",
            "UI_TREE",
            "SHOT",
            "BLOB",
            "EVIDENCE",
        ):
            from frostline_commands import interactive_specs as specs
        else:
            from frostline_commands import specs
        register(sub, getattr(specs, symbol), name=name, examples=examples)

    legacy_examples = cast(Callable[..., dict[str, object]], ex)
    if wanted("prewarm"):
        pw = sub.add_parser(
            "prewarm", help=argparse.SUPPRESS
        )  # canon4.12 (lab 4 L4-0060): setup and add call it
        pw.add_argument(
            "--app", action="append", required=True, help="simulator .app; repeatable"
        )
        pw.add_argument("--variant", default="")
        pw.add_argument("--timeout", type=float, default=420)
        pw.add_argument(
            "--shot", help="save a screenshot of the first app's first screen here"
        )
        pw.add_argument(
            "--cache",
            choices=("now", "later", "off"),
            default="now",
            help="canon4.15: the simulator shared cache: build it in "
            "the first launch (now), in the background after these launches (later; setup), or not at all (off)",
        )
        pw.add_argument(
            "--order",
            choices=("now", "later"),
            default="now",
            help="canon4.21: the first-touch order record: right after the "
            "launch (now), or by the background job after the shared cache is built (later; setup)",
        )
        CU.budget_args(pw)  # lab 4 L4-0100
    registered("ADD")
    registered("APPS")
    registered("REMOVE")
    registered("DATA")
    if wanted("push-file"):
        pf = sub.add_parser(
            "push-file",
            help="put a file or folder into an app's home on this device (its Documents by default)",
            **ex(
                "frostline push-file KeePassium vault.kdbx                Documents/vault.kdbx (On My iPhone > KeePassium)",
                "frostline push-file Delta game.nes --to files             On My iPhone (the document picker lists it)",
                'frostline push-file MyApp seed.json "Library/Application Support/seed.json" --to home',
            ),
        )
        pf.add_argument("app", help="the app (added name, bundle id or .app path)")
        pf.add_argument("source", help="a file or folder (- = a tar on stdin)")
        pf.add_argument(
            "dest",
            nargs="?",
            help="the name or relative path inside the place (end with / for a folder); default SOURCE's name",
        )
        pf.add_argument(
            "--to",
            choices=sorted(push_places),
            default="documents",
            help="documents (default), files (On My iPhone) or home",
        )
    if wanted("trust"):
        tr = sub.add_parser(
            "trust",
            help="root certificates every later launch of the selected device trusts",
            **ex(
                "frostline trust add-root lab-ca.pem   trust a local CA (PEM or DER) on this device's later launches",
                "frostline trust list",
                "frostline trust remove-root 8ddf7ef4",
            ),
        )
        tr.add_argument("action", choices=["add-root", "remove-root", "list"])
        tr.add_argument(
            "target",
            nargs="?",
            help="add-root: a certificate file; remove-root: 8+ hex digits of its sha256",
        )
    if wanted("bench"):
        bn = sub.add_parser(
            "bench",
            help="time what an agent cycle pays on this box (launch, start-up, ui-tree, screenshot, tap) and compare with the "
            "performance budgets: exit 0 = within budget (tools/frostline_bench.py)",
            **ex(
                "frostline bench --quick",
                "frostline bench --json",
                "frostline bench --app Hello --as Hello",
            ),
        )
        bn.add_argument(
            "--app",
            default="settings",
            help="an added app by name, or settings (default)",
        )
        bn.add_argument(
            "--as",
            dest="as_name",
            choices=("Hello", "Settings", "T3Code"),
            help="judge the app with this sample app's budgets",
        )
        bn.add_argument(
            "--reps",
            type=int,
            default=5,
            help="launches (default 5, the number the budgets are written for)",
        )
        bn.add_argument("--quick", action="store_true", help="one launch: a first look")
        bn.add_argument(
            "--scale",
            type=int,
            choices=(1, 3),
            help="the screen scale to launch at (default: the kit's rule for the app)",
        )
        bn.add_argument(
            "--budgets",
            metavar="FILE",
            help='budgets from a file ({"rules": [{mode, app, scale, metrics}]}, the release gate\'s format) instead of the built-in budgets',
        )
        bn.add_argument(
            "--allow-busy",
            action="store_true",
            help="measure although other devices are up",
        )
    if wanted("help"):
        hp = sub.add_parser("help", help="all commands")
        hp.add_argument(
            "topic",
            nargs="?",
            help="a command (frostline help up), or time: durations on a --time-scale device",
        )  # canon4.37.5: `help time` parses (main() answers it before the parser)
    registered("READ_RUN")
    registered("UP")
    if wanted("net"):
        import frostline_net_probe as NP

        NP.add_parser(sub, legacy_examples)
    registered("TEST")

    if wanted("artifacts"):
        import frostline_artifacts as ART

        ART.add_parser(sub, legacy_examples)

    if wanted("watch"):
        import frostline_region_record as REGION

        REGION.add_parser(sub, legacy_examples)
    if wanted("selftest"):
        sub.add_parser(
            "selftest",
            help="canon4.10: check the kit, the derived inputs, systemd --user, the CPU set and disk",
        )
    if wanted("snapshot"):
        sn = sub.add_parser(
            "snapshot",
            help="capture live threads, or save, restore, list and remove named app-data snapshots",
        )
        sn.add_argument("--timeout", type=float, default=20)
        sn.add_argument("--out", help=argparse.SUPPRESS)
        sn.add_argument(
            "--force", action="store_true", help=argparse.SUPPRESS
        )  # `snapshot save NAME APP --force` (OWN_FORCE: the parser is checked at this level)
        snap = sn.add_subparsers(dest="action")
        save = snap.add_parser(
            "save", help="save a stopped app’s data as a named snapshot"
        )
        restore = snap.add_parser(
            "restore", help="clone a named snapshot into an empty device store"
        )
        snap.add_parser(
            "list", help="your snapshots: name, app, size, when, and your quota"
        )
        remove = snap.add_parser("rm", help="delete one of your snapshots")
        for variant in (save, restore, remove):
            variant.add_argument("snapshot_name", metavar="NAME")
        for variant in (save, restore):
            variant.add_argument(
                "--limit-mib",
                type=int,
                help="refuse a copy above this size (default 2048 MiB)",
            )
        save.add_argument("snapshot_app", metavar="APP")
        save.add_argument(
            "--force",
            action="store_true",
            default=argparse.SUPPRESS,
            help="replace a snapshot of this name (default: refuse)",
        )
    registered("DOWN")
    registered("PS")
    registered("STATUS")
    registered("DEVICES")
    registered("SCREENSHOT")
    registered("GC")
    if wanted("forward"):
        fwp = sub.add_parser(
            "forward",
            help="what this device can reach through its owner's laptop: `forward ls`. A forward is added from the laptop client (frostline forward 8081): the device then reaches ADDRESS:PORT and the connection leaves from the laptop, e.g. to a local dev server or backend only the laptop can reach",
            **ex(
                "frostline forward ls",
                "frostline forward address",
                "on the laptop: frostline forward 8081",
            ),
        )
        fwp.add_argument(
            "action",
            choices=["ls", "address", "agent", "ended"],
            help="ls: this device's live forwards; address: the loopback address this device reaches them at; agent: the box end, started by the laptop client (frames on stdin/stdout)",
        )
        fwp.add_argument("--id", help=argparse.SUPPRESS)
        fwp.add_argument("--port", type=int, help=argparse.SUPPRESS)
        fwp.add_argument("--name", help=argparse.SUPPRESS)
        fwp.add_argument("--why", help=argparse.SUPPRESS)
        fwp.add_argument("--localhost", action="store_true", help=argparse.SUPPRESS)
    registered("STATS")
    registered("DO_COMMAND")
    if wanted("open-url"):
        import frostline_open_url as URL

        URL.add_parser(sub, legacy_examples)
    registered("LOOK")
    registered("TAP")
    registered("ROTATE")
    if wanted("posture", "appearance"):
        import frostline_posture as POSTURE

        POSTURE.add_display_parsers(sub, legacy_examples, duration, command=command)
    if wanted("audio"):
        au = sub.add_parser(
            "audio",
            help="the device's sound output, captured on the device clock (16-bit WAV): stats, copy, mux with a frame capture (lab 2 C109)",
        )
        au.add_argument("--out", help="copy the WAV here (or, with --mux, the MP4)")
        au.add_argument(
            "--mux",
            metavar="FRAMES_DIR",
            help="a frame capture (frames.raw + frames.json, CLOCK_MONOTONIC times) to mux with the audio",
        )
        au.add_argument(
            "--fps", type=int, default=60, help="with --mux: the video grid"
        )
        au.add_argument(
            "--window", type=float, default=1.0, help="stats window in seconds"
        )
        au.add_argument(
            "--per-window", action="store_true", help="list RMS/peak for every window"
        )
    if wanted("ocr"):
        oc = sub.add_parser(
            "ocr",
            help="visible text on the current frame: OCR lines with boxes in points (lab 4 L4-0109)",
        )
        oc.add_argument("--text", help="only the places showing this text")
        oc.add_argument("--contains", action="store_true")
    registered("DOUBLE_TAP")
    registered("PINCH")
    if wanted("multitouch"):
        mt = sub.add_parser("multitouch", help="up to 5 fingers from a JSON path list ")
        mt.add_argument("path")
        mt.add_argument(
            "--semantics",
            choices=("frames", "xctest"),
            help="frames (default): the samples, linearly interpolated at frame_ms; xctest: play them as XCTest pointer-path "
            "events, the way Apple's simulator does for XCUITest and agent-device (60 Hz, Recap's curve)",
        )
    registered("SWIPE")
    registered("RECORD")
    if wanted("capture"):
        cp = sub.add_parser(
            "capture",
            help="one command: run a flow with the recorder on at the native scale and encode at --fps (real time; --time-scale auto picks a slowed clock)",
            **ex(
                "frostline capture /tmp/clip --app SampleApp --flow pan.yaml --scale 3 --fps 60",
                'frostline capture /tmp/clip --app SampleApp --setup open-map.yaml --check "visible:Search" --flow pan.yaml',
                "frostline capture /tmp/clip --app SampleApp --flow pan.yaml --time-scale auto   (a slowed clock for a smooth 60 fps clip)",
                "frostline capture /tmp/clip --app SampleApp --flow pan.yaml --time-scale 16 --no-rehearse",
            ),
        )
        cp.add_argument(
            "out",
            help="a new directory: capture.mp4, capture.json, take-tsN/ (frames + times), flow-tsN/ (the flow report)",
        )
        cp.add_argument(
            "--app", required=True, help="the added app name (frostline apps)"
        )
        cp.add_argument(
            "--flow",
            required=True,
            help="the flow to capture (.yaml Maestro subset, or .json run with --live)",
        )
        cp.add_argument(
            "--setup",
            metavar="FLOW",
            help="a flow that reaches the screen first; it runs before the recorder starts and is not in the clip",
        )
        cp.add_argument(
            "--check",
            action="append",
            metavar="COND",
            help="must hold before the recorder starts (after --setup), else nothing is recorded and capture fails with "
            "exit 16 and a screenshot: visible:LABEL, gone:LABEL or pixel:X,Y,W,H=RRGGBB@P (frostline expect --help). "
            "Repeatable; checked in the rehearsal and in every take",
        )
        cp.add_argument(
            "--check-timeout",
            type=duration,
            default=None,
            help=f"app seconds to wait for --check (default {EXPECT_TIMEOUT_S:g})",
        )
        cp.add_argument(
            "--retries",
            type=int,
            default=None,
            metavar="K",
            help="takes to add at the next time scale when the app's own present rate shows the scale was too low "
            "(more than 10 %% of its motion intervals late) or frames were missed (default 1 with --time-scale auto, 0 with N)",
        )
        cp.add_argument(
            "--scale",
            default="3",
            choices=("1", "2", "3"),
            help="the screen scale the app sees and the clip has (default 3)",
        )
        cp.add_argument(
            "--fps", type=int, default=60, help="the clip's frame rate (default 60)"
        )
        cp.add_argument(
            "--time-scale",
            default="1",
            help="1 (default): the app's clock runs in real time, as for a user; the clip is what a real run looks like, "
            "with the frames this box could present. N, or auto (from a rehearsal's measured frame cost), slows the app's clock for a smooth clip: "
            "opt in, because a slowed clock breaks what an app times (undo windows, debounces, toasts)",
        )
        cp.add_argument(
            "--rehearse",
            action="store_true",
            help="with --time-scale 1 or N: also rehearse the flow once first (auto always does)",
        )
        cp.add_argument(
            "--seconds",
            type=float,
            help="the longest take in app seconds (default up to 120 within the raw frame budget)",
        )
        cp.add_argument(
            "--max-missed",
            type=int,
            default=None,
            help="presented frames the take may miss before capture fails (default 0 with --time-scale auto or N; with 1 the missed frames are reported, not failed: the clip shows real time)",
        )
        cp.add_argument(
            "--max-mb",
            type=int,
            default=24576,
            help="the take fails when its frames pass this before the flow ends (default 24576: about 30 s of 3x at 60 fps)",
        )
        cp.add_argument(
            "--no-rehearse",
            action="store_true",
            help="skip the rehearsal of --time-scale auto (needs --time-scale N)",
        )
        cp.add_argument(
            "--up-arg",
            action="append",
            metavar="ARG",
            help="an extra argument for both launches, repeatable "
            "(--up-arg=--location --up-arg=25.8,-80.2 --up-arg=--variant --up-arg=alertallow)",
        )
    if wanted("take", "frame"):
        import frostline_frame as FRAME

        FRAME.add_parsers(sub, legacy_examples, command=command)

    registered("TYPE")
    registered("HOLD")
    registered("KEY")
    if wanted("locate"):
        loc = sub.add_parser(
            "locate",
            help="deterministic element locator over current rows (label, role, position, next-to, ordinals); returns up to 5 candidates with scores and resolved/ambiguous",
            **ex(
                'frostline locate "the past tab"',
                'frostline tap --locate "top right button"',
                'frostline type --locate "username field" "alice"',
            ),
        )
        loc.add_argument("query", help="plain description of the element to locate")
    registered("WAIT_STABLE")
    registered("WAIT_HOME")
    registered("LOGS")
    registered("WAIT")
    registered("RUN")
    registered("UI_TREE")
    registered("WAIT_FOR")
    registered("MOTION")
    if wanted("explore"):
        xp = sub.add_parser(
            "explore",
            help="crawl an app within a budget and report what looks wrong on every screen",
            **ex(
                "frostline explore Wikipedia --out /tmp/x3",
                "frostline explore Wikipedia --scale 1 --out /tmp/x1",
                "frostline explore diff /tmp/x3 /tmp/x1 --names 3x,1x",
            ),
        )
        xp.add_argument(
            "app",
            help='an added app (frostline apps), or "diff" with two explore directories',
        )
        xp.add_argument("more", nargs="*", help=argparse.SUPPRESS)
        xp.add_argument(
            "--out",
            help="directory for explore.json, sheet.md, sheet.html and the pictures",
        )
        xp.add_argument(
            "--screens",
            type=int,
            default=40,
            help="stop recording new screens after this many (default 40)",
        )
        xp.add_argument(
            "--depth",
            type=int,
            default=3,
            help="tap nothing on screens this many taps from the first screen (default 3); they are still recorded and judged",
        )
        xp.add_argument(
            "--minutes",
            type=float,
            default=10,
            help="stop tapping after this many wall minutes (default 10)",
        )
        xp.add_argument(
            "--per-screen",
            type=int,
            default=10,
            help="taps tried per screen (default 10)",
        )
        xp.add_argument(
            "--scale",
            type=int,
            choices=(1, 2, 3),
            help="the screen scale for this crawl (default: the device default)",
        )
        xp.add_argument(
            "--device-type",
            metavar="NAME",
            help="device screen size and identity (as frostline up --device-type)",
        )
        xp.add_argument(
            "--skip",
            metavar="REGEX",
            help="also never tap labels matching this (added to the built-in list)",
        )
        xp.add_argument("--only", metavar="REGEX", help="tap only labels matching this")
        xp.add_argument(
            "--alerts",
            choices=("allow", "deny"),
            default="allow",
            help="how permission alerts are answered (default allow)",
        )
        xp.add_argument(
            "--clear-state",
            action="store_true",
            help="start from a fresh install of the app",
        )
        xp.add_argument(
            "--sign-in-flow",
            metavar="LOGIN.yaml",
            help="run a Maestro flow before crawling a local test account",
        )
        xp.add_argument(
            "--signed-in",
            metavar="LABEL",
            help="visible label that confirms successful sign-in",
        )
        xp.add_argument(
            "--sign-in-env",
            metavar="FILE",
            help="private KEY=VALUE credentials file or - for stdin, as for frostline flow",
        )
        xp.add_argument("--names", help="diff: names for the two crawls, e.g. 3x,1x")
        xp.add_argument(
            "--quiet-progress", action="store_true", help="no progress lines on stderr"
        )
    if wanted("strip"):
        st = sub.add_parser(
            "strip",
            help="contact sheet of a recording at fixed app-time steps (PNG)",
            **ex(
                "frostline strip /tmp/take",
                "frostline strip /tmp/take --every 50 --from 200 --to 900",
                'frostline strip /tmp/take --element "Card" --count 8',
            ),
        )
        st.add_argument("recording", help="a frostline record directory")
        st.add_argument(
            "--out", help="directory for strip.png (default: the recording)"
        )
        st.add_argument("--name", help=argparse.SUPPRESS)
        st.add_argument("--every", type=float, help="one tile every MS of app time")
        st.add_argument(
            "--count", type=int, default=12, help="tiles over the window (default 12)"
        )
        st.add_argument(
            "--from", type=float, help="window start, ms from the first frame"
        )
        st.add_argument("--to", type=float, help="window end, ms from the first frame")
        st.add_argument("--cols", type=int)
        st.add_argument("--crop", help="x,y,w,h in points")
        st.add_argument(
            "--element",
            help="crop to this element's bounds over the window (needs a motion export)",
        )
        st.add_argument(
            "--motion", help="the motion export (default: RECORDING/motion)"
        )
    registered("TAP_LABEL")
    registered(
        "TAP_LABEL",
        name="find",
        examples=(
            'frostline find "Settings"',
            'frostline find "Sign" --contains --wait 5',
        ),
    )
    registered("BACK")
    add_input_options(sub.choices)
    registered("EXPECT")
    registered("DOCTOR")
    if wanted("report"):
        rp = sub.add_parser(
            "report",
            help="one scrubbed, audited .tar.gz bug bundle for the last session (never uploads)",
            **ex(
                "frostline report",
                "frostline report --run DIR",
                "frostline report --run SID --out /tmp --max-mb 25",
            ),
        )
        rp.add_argument(
            "--run", help="a run directory or session id (default: the last session)"
        )
        rp.add_argument(
            "--out", help="write the bundle into this directory (default: .)"
        )
        rp.add_argument(
            "--max-mb",
            type=float,
            default=25.0,
            help="bundle size cap in MB (default 25)",
        )
        rp.add_argument(
            "--shots",
            type=int,
            default=6,
            help="how many screenshots to include (default 6)",
        )
        rp.add_argument(
            "--redact", help="optional JSON file of extra secret values to redact"
        )
        rp.add_argument(
            "--usage",
            action="store_true",
            help="instead of a bundle: sum the call journal (FROSTLINE_JOURNAL) per verb: calls, wall ms, result bytes, images, errors by class; --run TAG (or --tag) picks one FROSTLINE_EVAL_RUN",
        )
        rp.add_argument(
            "--journal",
            help="with --usage: the journal file (default: $FROSTLINE_JOURNAL)",
        )
        rp.add_argument(
            "--tag", help="with --usage: only the calls of this FROSTLINE_EVAL_RUN tag"
        )

    if wanted("autopsy"):
        from frostline_autopsy import add_parser as add_autopsy_parser

        add_autopsy_parser(sub, legacy_examples)
    registered("SHOT")
    registered("BLOB")
    registered("EVIDENCE")
    registered("RELAUNCH")
    registered("FLOW")
    if wanted("use"):
        us = sub.add_parser(
            "use",
            help="set, show or clear the default device of your agent session (needs one: frostline session start); a session starts on its own device a-ID",
            **ex("frostline use", "frostline use d2", "frostline use --clear"),
        )
        us.add_argument(
            "name",
            nargs="?",
            help="device name to make the session's default for subsequent commands",
        )
        us.add_argument(
            "--clear", action="store_true", help="back to the session's own device a-ID"
        )
    if wanted("session"):
        ss = sub.add_parser(
            "session",
            help="one agent = one session = its own device: start a session (prints the line that makes a shell it), list yours, end one",
            **ex(
                "eval $(frostline session start)",
                "frostline session start --name dj-lane",
                "frostline session list",
                "frostline session end ID",
            ),
        )
        ss.add_argument(
            "action", nargs="?", default="list", choices=("start", "list", "end")
        )
        ss.add_argument("id", nargs="?", help="the session to end")
        ss.add_argument(
            "--name",
            help="start: the session's name instead of a random id (letters, digits, hyphens, 14 at most); its device is a-NAME",
        )
        ss.add_argument(
            "--keep",
            action="store_true",
            help="start: the session is not ended when its connection goes (frostline session end does)",
        )
        ss.add_argument(
            "--grace",
            metavar="S",
            help="start: seconds after the connection goes before the device is stopped (default 120)",
        )
    if wanted("compare"):
        cm = sub.add_parser(
            "compare",
            help="compare two simulator builds of your app with the same staged flow: "
            "the base runs twice (what differs between those runs is noise), the head once; "
            "exit 41 when a step changed, 0 when none did or every change is in --approve FILE, 11 when the flow failed, 40 infrastructure",
            **ex(
                "frostline compare --base-app build/Base.app --head-app build/Head.app --flow login.yaml",
            ),
        )
        cm.add_argument(
            "--base-app",
            metavar="PATH.app",
            help="base simulator .app bundle",
        )
        cm.add_argument(
            "--head-app",
            metavar="PATH.app",
            help="head simulator .app bundle",
        )
        cm.add_argument(
            "--max-stage-mb",
            metavar="MB",
            type=float,
            help="maximum total staged input size in MiB for --base-app/--head-app/--flow (default 2048)",
        )
        cm.add_argument(
            "--flow",
            metavar="FILE.yaml",
            help="Maestro flow file to run on both builds",
        )
        cm.add_argument(
            "--out",
            metavar="DIR",
            help="where the pictures and the result go (default frostline-compare-NAME-BASE-HEAD)",
        )
        cm.add_argument(
            "--approve",
            metavar="FILE",
            help="a JSON or YAML list of {step, region?, labels?} a reviewer accepted: those changes report approved and do not fail",
        )
        cm.add_argument(
            "--report-only",
            action="store_true",
            help="always exit 0; the report and result say what changed",
        )
        cm.add_argument(
            "--pixels",
            choices=("measured", "off"),
            default="measured",
            help="measured: pictures compared with the noise between the two base runs left out; off: rows only",
        )
        cm.add_argument(
            "--head-ready",
            metavar="TEXT",
            help="the label the head shows when it is ready, before the flow starts on the head build",
        )
    if wanted("_scrub"):
        sub.add_parser(
            "_scrub"
        )  # lab 4 L4-0151 (hidden): the scoreboard's secret scrub of this state's own run dirs
    if wanted("ls-prep"):
        lp = sub.add_parser(
            "ls-prep",
            help="seed the LaunchServices store and keep an app's registration (one services launch)",
        )
        lp.add_argument(
            "app", help="an app name from frostline apps, or an .app directory"
        )
    if wanted("_ls-prep"):
        lpb = sub.add_parser(
            "_ls-prep"
        )  # lab 2 C58 (hidden): the background form `add` starts
        lpb.add_argument("--app", required=True)
    if wanted("_cache-build"):
        cb = sub.add_parser(
            "_cache-build"
        )  # canon4.15 (hidden): the background shared-cache build
        cb.add_argument("--app", required=True)
        cb.add_argument("--variant", default="")
        cb.add_argument("--why", default="")
        cb.add_argument(
            "--reorder-only", action="store_true"
        )  # lab 4 L4-0122: the pending order-record pass only
        cb.add_argument(
            "--ls-only", action="store_true"
        )  # canon4.19: the queued LaunchServices preps only
    if wanted("_warm-wait"):
        ww = sub.add_parser(
            "_warm-wait"
        )  # canon4.34 (hidden): frostline update's warm-up on the installed route (kick, then wait)
        ww.add_argument("--since", type=float, default=0)
        ww.add_argument("--timeout", type=float, default=TEAM_CACHE_WARM_TIMEOUT_S)
    if wanted("_views-gc"):
        vg = sub.add_parser(
            "_views-gc"
        )  # canon4.34 (hidden): remove cached resource views of old kits (frostline_views.py)
        vg.add_argument("--keep", type=int, default=None)
        vg.add_argument("--dry-run", action="store_true")
    if wanted("_cache-kick"):
        ck = sub.add_parser(
            "_cache-kick"
        )  # canon4.24 (hidden): setup on an already set-up state starts the shared-cache build
        ck.add_argument("--app", required=True)
    if wanted("_order-check"):
        oc = sub.add_parser(
            "_order-check"
        )  # lab 4 L4-0134 (hidden): the detached order-record check after first UI
        oc.add_argument("--sid", required=True)
        oc.add_argument("--app", default="")
        oc.add_argument("--variant", default="")
    if wanted("_supervise"):
        sv = sub.add_parser("_supervise")
        sv.add_argument("sid")
        sv.add_argument(
            "--step", default=None
        )  # go-device-worker: one decision for the parked Go supervisor
        sv.add_argument(
            "--resume-fd", type=int, default=None
        )  # go-device-worker: back from the parked Go supervisor
        sv.add_argument("--resume-sha256", default=None)
        sv.add_argument("overlay_source", nargs="?", help=argparse.SUPPRESS)
        sv.add_argument("--pool-refill", action="store_true", help=argparse.SUPPRESS)
    G.add_timeouts(sub.choices)  # tooling lane: every verb takes --timeout
    public_help(p)
    CU.fill_examples(
        p
    )  # tooling lane r3: every verb has an example (help VERB, help --json)
    return p


# lab 4 L4-0189 (dogfood 4.34 #10): help text carried where each option came from ("lab 3 v62: ...", "(lab 4 L4-0109)",
# "canon4.24: ..."). Users see the option, not the provenance: it is stripped from every description, epilog and option help
# when the parser is built (the source comments keep it). PROVENANCE is the shape test_public_help checks for.
PROVENANCE = r"(?:lab ?\d(?: (?:v\d+|t\d+|C\d+|P\d+|glass phase \w+))?(?: L\d-\d{4})?|L\d-\d{4}|canon ?4\.\d+(?:\.\d+)?(?: r\d+)?(?: lab bisect)?|devx DX-\d{4})"
_PROV_LEAD = re.compile(
    r"^(?:" + PROVENANCE + r"(?:, ?" + PROVENANCE + r")*)(?: \([^)]*\))?: "
)
_PROV_PAREN = re.compile(r" ?\((?:" + PROVENANCE + r")(?:[;,] ?[^)]*)?\)")
_PROV_ANY = re.compile(r"\b" + PROVENANCE + r"\b")


def public_text(text: str | None) -> str | None:
    """strip lab/canon provenance from one help string (see PROVENANCE)"""
    if not isinstance(text, str) or text == argparse.SUPPRESS:
        return text
    t = _PROV_LEAD.sub("", text)
    t = _PROV_PAREN.sub("", t)
    t = re.sub(r"[;,] ?" + PROVENANCE + r"(?=\))", "", t)  # "(... ; L4-0109)"
    t = re.sub(
        r"(?m)(?:^|(?<=[.;] ))" + PROVENANCE + r"[:,] ", "", t
    )  # "... . lab 3 v58: ..."
    return t


def public_help(p: argparse.ArgumentParser, seen: set[int] | None = None) -> None:
    seen = seen if seen is not None else set()
    if id(p) in seen:
        return
    seen.add(id(p))
    p.description, p.epilog = public_text(p.description), public_text(p.epilog)
    for act in p._actions:
        act.help = public_text(act.help)
        if isinstance(act, argparse._SubParsersAction):
            for ca in act._choices_actions:
                ca.help = public_text(ca.help)
            for sp in act.choices.values():
                public_help(sp, seen)
