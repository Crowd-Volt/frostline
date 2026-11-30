"""Assemble the CLI grammar and normalize public help."""

import argparse
import re
from collections.abc import Callable, Iterable
from typing import TypedDict, cast

import frostline_cliux as CU
import frostline_guard as G
from frostline_commands.defaults import TEAM_CACHE_WARM_TIMEOUT_S

_REGISTERED_NAMES = {
    "READ_RUN": "_read-run",
    "SHOT": "_shot",
    "BLOB": "_blob",
    "OWNER": "_owner",
    "SESSION": "_session",
    "ENROLL": "_enroll",
    "EVIDENCE": "_evidence",
}


NET_PROBE_HELP = """origins the probe reaches:
  public hosts the app has already reached, with no setup.
  private, loopback, link-local and tailnet hosts (10/8, 172.16/12, 192.168/16, 100.64.0.0/10, fd7a:115c:a1e0::/48):
    only when the box administrator lists the exact origin, one line each, in /etc/frostline/probe-origins
    (a root-owned file in a root-owned directory, no group or world write). A tailnet host on another machine
    needs the line, e.g. https://laptop.example.ts.net:8447
  never: cloud metadata, 100.100.100.0/24 (Tailscale's services) and this box's own tailnet addresses, even when listed.
    To reach a backend on the box, run it where you run the client and use frostline forward PORT."""

PNG_HELP = "include the PNG in the JSON result"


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
            "OWNER",
            "SESSION",
            "ENROLL",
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
        net = sub.add_parser(
            "net",
            help="inspect the running device's HTTP(S) connection",
            **ex(
                "frostline net probe 'https://api.example.test/health' --method HEAD",
            ),
        )
        probe = net.add_subparsers(dest="action", required=True).add_parser(
            "probe",
            help="make a read-only HTTP(S) request inside the app",
            formatter_class=argparse.RawDescriptionHelpFormatter,
            epilog=NET_PROBE_HELP,
        )
        probe.add_argument("url")
        probe.add_argument("--method", choices=("GET", "HEAD"), default="GET")
        probe.add_argument(
            "--contains",
            help="look for this UTF-8 text in the first 64 KiB of a GET response",
        )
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
            choices=["ls", "address", "agent"],
            help="ls: this device's live forwards; address: the loopback address this device reaches them at; agent: the box end, started by the laptop client (frames on stdin/stdout)",
        )
        fwp.add_argument("--id", help=argparse.SUPPRESS)
        fwp.add_argument("--port", type=int, help=argparse.SUPPRESS)
        fwp.add_argument("--name", help=argparse.SUPPRESS)
        fwp.add_argument("--localhost", action="store_true", help=argparse.SUPPRESS)
    if wanted("_forward-agent"):
        fa = sub.add_parser(
            "_forward-agent"
        )  # (hidden): the box end of a forward, started by the forward supervisor as the service user (frostline_forward_lease)
        fa.add_argument("--id", required=True)
        fa.add_argument("--port", type=int, required=True)
        fa.add_argument("--name")
        fa.add_argument("--localhost", action="store_true")
    if wanted("_forward-ended"):
        fe = sub.add_parser(
            "_forward-ended"
        )  # (hidden): the forward supervisor's note that an agent ended: its record says why and the device's DNS socket is put back
        fe.add_argument("--id", required=True)
        fe.add_argument("--why", required=True)
    registered("STATS")
    if wanted("open-url"):
        link = sub.add_parser(
            "open-url",
            help="open a URL on the selected device and capture a fresh presentation",
            **ex("frostline open-url 'myapp://fixture/list'"),
        )
        link.add_argument("url")
        link.add_argument(
            "--wait",
            metavar="S",
            help="wait up to S s (0.1-20; default 4) for a new frame",
        )
        link.add_argument("--inline-png", action="store_true", help=PNG_HELP)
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
    if wanted("take", "frame"):
        import frostline_frame as FRAME

        FRAME.add_parsers(sub, legacy_examples, command=command)

    registered("TYPE")
    registered("KEY")
    registered("WAIT_STABLE")
    registered("LOGS")
    registered("WAIT")
    registered("RUN")
    registered("UI_TREE")
    registered("WAIT_FOR")
    registered("MOTION")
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
    registered("OWNER")
    registered("SESSION")
    registered("ENROLL")
    registered("EVIDENCE")
    registered("RELAUNCH")
    registered("FLOW")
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
    if wanted("_warm-app"):
        wa = sub.add_parser(
            "_warm-app"
        )  # (hidden): what `add` leaves to the launch machinery once the Go core filed an app: the warm-up launch, the LS prep
        wa.add_argument("--app", required=True)
        wa.add_argument("--name", required=True)
        wa.add_argument("--bundle-id", default=None)
        wa.add_argument("--no-warm", action="store_true")
    if wanted("_up-step"):
        us = sub.add_parser(
            "_up-step"
        )  # (hidden): the host phases of `up`, one per process, asked by the Go verb (service/verbs/lifecycle/up.go)
        us.add_argument("phase", choices=["check", "launch", "finish", "run"])
        us.add_argument("--argv", required=True)
        us.add_argument("--app-path", default=None)
        us.add_argument("--carry", default=None)
        us.add_argument("--running", action="store_true")
        us.add_argument("--transient", default="{}")
    if wanted("_relaunch-step"):
        rs = sub.add_parser(
            "_relaunch-step"
        )  # (hidden): `relaunch` as the Go verb (service/verbs/lifecycle/relaunch.go) asks for it
        rs.add_argument("--argv", required=True)
        rs.add_argument("--app-path", default=None)
    if wanted("_down-step"):
        ds = sub.add_parser(
            "_down-step"
        )  # (core-only): the host effects of `down`, one phase per process, asked by the Go verb (service/verbs/lifecycle/down.go). It takes no session record and no scope: the step reads the record from the store and takes who may be stopped from the caller it runs as (REVIEW-1787 B1)
        ds.add_argument(
            "phase",
            choices=[
                "begin",
                "refuse",
                "ask",
                "reap",
                "finish",
                "end",
                "all-begin",
                "all-end",
            ],
        )
        ds.add_argument("--sid", default=None)
        ds.add_argument("--session", default=None)
        ds.add_argument("--started-before", type=float, default=None)
        ds.add_argument("--only-unclaimed", dest="unclaimed", action="store_true")
        ds.add_argument("--timeout", type=float, default=240)
        ds.add_argument("--no-refill", action="store_true")
        ds.add_argument("--wait", action="store_true")
        ds.add_argument("--why", default=None)
        ds.add_argument("--message", default=None)
        ds.add_argument("--execs", default=None)
        ds.add_argument("--audio", default=None)
        ds.add_argument("--alive-at-down", action="store_true")
        ds.add_argument("--pool-epoch", type=int, default=None)
        ds.add_argument("--prefixes", default="[]")
        ds.add_argument("--meant", default="[]")
        ds.add_argument("--started", type=float, default=0.0)
        ds.add_argument("--finish-by", type=float, default=0.0)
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
