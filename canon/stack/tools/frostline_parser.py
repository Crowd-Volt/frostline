"""Assemble the CLI grammar and normalize public help."""

import argparse
import re
from collections.abc import Callable
from typing import TypedDict, cast

import frostline_cliux as CU
import frostline_guard as G
from frostline_commands.defaults import TEAM_CACHE_WARM_TIMEOUT_S

_REGISTERED_NAMES = {
    "READ_RUN": "_read-run",
    "SHOT": "_shot",
    "BLOB": "_blob",
    "SESSION": "_session",
    "ENROLL": "_enroll",
    "CLAIM": "claim",
    "EVIDENCE": "_evidence",
    "PS": "_ps",
    "ADMIT": "_admit",
}


PRIVACY_ACTIONS = ("grant", "revoke", "reset")
PRIVACY_SERVICES = (
    "all calendar camera contacts location location-always media-library microphone motion"
    " notifications photos photos-add reminders siri speech tracking"
).split()
NET_PROBE_HELP = """origins the probe reaches:
  public hosts the app has already reached, with no setup.
  private, loopback, link-local and tailnet hosts (10/8, 172.16/12,
    192.168/16, 100.64.0.0/10, fd7a:115c:a1e0::/48): only if the box admin
    lists the exact origin, one per line, in /etc/frostline/probe-origins
    (root-owned, no group or world write): https://laptop.example.ts.net:8447
  never, even when listed: cloud metadata, 100.100.100.0/24, own tailnet IPs.
For a backend on the box, run frostline net forward PORT where the client is."""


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
    *,
    command: str | None = None,
) -> argparse.ArgumentParser:
    p = parser_type(
        prog="frostline",
        allow_abbrev=False,
        description=description,
        epilog="also: frostline setup [--status|--verify|--derive|--xctest-platform DIR] (the iOS runtime, once); "
        "frostline mcp (the tools over MCP stdio); frostline mcp skill (the agent cheat sheet, docs/agent/SKILL.md). See docs/ALPHA-QUICKSTART.md.",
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
            "LOOK",
            "TAP",
            "SHOT",
            "BLOB",
            "SESSION",
            "ENROLL",
            "CLAIM",
            "EVIDENCE",
            "PS",
            "ADMIT",
            "LIVE",
            "SCENE",
        ):
            from frostline_commands import interactive_specs as specs
        elif symbol in ("UP", "RELAUNCH"):
            from frostline_commands import launch_specs as specs
        else:
            from frostline_commands import specs
        register(sub, getattr(specs, symbol), name=name, examples=examples)

    legacy_examples = cast(Callable[..., dict[str, object]], ex)
    if wanted("_prewarm"):
        pw = sub.add_parser(
            "_prewarm", help=argparse.SUPPRESS
        )  # canon4.12 (lab 4 L4-0060) (hidden): setup calls it
        pw.add_argument(
            "--app", action="append", required=True, help="simulator .app; repeatable"
        )
        pw.add_argument("--variant", default="")
        pw.add_argument(
            "--runtime",
            help="the setup key of an iOS beside the default one, whose own app --app is",
        )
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
        pw.add_argument(
            "--maps",
            action="store_true",
            help="instead: a phone without an app fetches the maps that every phone starts with",
        )
        CU.budget_args(pw)  # lab 4 L4-0100

    def leaf(group: argparse._SubParsersAction, symbol: str, name: str) -> None:
        from frostline_commands import interactive_specs, specs

        module = interactive_specs if symbol == "CLAIM" else specs
        register(group, getattr(module, symbol), name=name)

    if wanted("app"):
        app = sub.add_parser(
            "app",
            help="the simulator builds installed on this box: add, list, remove",
            **ex(
                "frostline app add MyApp.app",
                "frostline app list",
                "frostline app remove MyApp",
            ),
        )
        group = app.add_subparsers(dest="action", required=True)
        leaf(group, "ADD", "add")
        leaf(group, "APPS", "list")
        leaf(group, "REMOVE", "remove")
    if wanted("state"):
        state = sub.add_parser(
            "state",
            help="your apps' kept data and named snapshots: list, clear, save, restore, rm, push",
            **ex(
                "frostline state list",
                "frostline state save signed-in --app MyApp",
                "frostline state push MyApp vault.kdbx",
            ),
        )
        group = state.add_subparsers(dest="action", required=True)
        leaf(group, "STATE_LIST", "list")
        leaf(group, "STATE_CLEAR", "clear")
        leaf(group, "STATE_SAVE", "save")
        leaf(group, "STATE_RESTORE", "restore")
        leaf(group, "STATE_RM", "rm")
        leaf(group, "PUSH_FILE", "push")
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
            help="the device's network: inspect and fake the app's HTTP calls, probe a backend, or forward ports from this machine",
            **ex(
                "frostline net fake --status 500   (the app thinks its server is broken)",
                "frostline net calls",
                "frostline net probe 'https://api.example.test/health' --method HEAD",
                "frostline net status",
                "on the laptop: frostline net forward 8081",
            ),
        )
        nets = net.add_subparsers(dest="action", required=True)
        for name, line in (
            (
                "net calls",
                "the HTTP calls the app made: address, status, time, size, and one in full",
            ),
            (
                "net fake",
                "answer the app in its server's place: an error, an empty list, no internet, a slow answer",
            ),
            ("net clear", "take the fakes back"),
            (
                "net record",
                "save captured HTTP responses to a deterministic cassette file for net replay",
            ),
            (
                "net replay",
                "load a recorded cassette into the device to replay responses deterministically",
            ),
        ):
            CU.catalog_parser(nets, name, line)
        probe = nets.add_parser(
            "probe",
            help="make a read-only HTTP(S) request inside the app",
            formatter_class=argparse.RawDescriptionHelpFormatter,
            epilog=NET_PROBE_HELP,
        )
        probe.add_argument("url", help="the http(s) URL to request")
        probe.add_argument(
            "--method", choices=("GET", "HEAD"), default="GET", help="GET or HEAD"
        )
        probe.add_argument(
            "--contains",
            help="look for this UTF-8 text in the first 64 KiB of a GET response",
        )
        nets.add_parser(
            "status",
            help="the forwards this device carries and the address it reaches them at",
        )
        fwd = nets.add_parser(
            "forward",
            help="on the machine that holds a backend: the device reaches PORT, and each connection leaves from here to localhost:PORT (--to localhost:P for another port). A forward you start is the consent: the box never starts one, and targets stay on this machine's loopback",
            formatter_class=argparse.RawDescriptionHelpFormatter,
            epilog="examples:\n  frostline net forward 8081\n  frostline net forward 8081 --to localhost:3000\n  frostline net forward 8081 --end",
        )
        fwd.add_argument(
            "port",
            metavar="PORT",
            help="the port the device reaches (NAME:PORT also names the host the app uses)",
        )
        fwd.add_argument(
            "--to",
            metavar="localhost:P",
            help="the target on this machine's loopback (default: localhost:PORT)",
        )
        fwd.add_argument("--end", action="store_true", help="end the forward of PORT")
        fwd.add_argument("--as", dest="alias", help=argparse.SUPPRESS)
        fwd.add_argument(
            "--localhost",
            action="store_true",
            help="the running app reaches it at its own localhost:PORT too",
        )
    if wanted("test"):
        tp = sub.add_parser(
            "test",
            help="run an XCTest bundle (test xctest) or a flow file (test flow), or save what was just done as one (test save)",
            **ex(
                "frostline test xctest path/to/test-products --list --json",
                "frostline test flow flows/login.yaml",
                "frostline test save login.yaml   (what you just did, as a flow)",
            ),
        )
        tests = tp.add_subparsers(
            dest="action", required=True, parser_class=parser_type
        )
        from frostline_commands import specs as test_specs

        register(tests, test_specs.TEST, name="xctest")
        # `test flow` runs the flow engine: its handler, guard and policy keys are the engine's own, `flow`
        register(tests, test_specs.FLOW, name="flow").set_defaults(cmd="flow")
        CU.catalog_parser(
            tests,
            "test save",
            "write down what was just done on the device, as a flow",
        )

    if wanted("artifacts"):
        import frostline_artifacts as ART

        ART.add_parser(sub, legacy_examples)

    registered("DOWN")
    registered("PS")
    registered("ADMIT")
    registered("LIVE")
    registered("SCENE")
    registered("VERSION")
    registered("STATUS")
    if wanted("device"):
        device = sub.add_parser(
            "device",
            help="the devices on this box, their settings and tools: list, types, claim, rotate, posture, pause, resume, appearance, open-url, clipboard, push, privacy, face-id, profile, memory, background-task, web, haptics, at, location, keyboard, media, shake, home, foreground, lock, unlock, hold, release, ask, spawn, trust, untrust",
            **ex(
                "frostline device list",
                "frostline device rotate landscape-left",
                "frostline device open-url 'myapp://fixture/list'",
            ),
        )
        group = device.add_subparsers(dest="action", required=True)
        leaf(group, "DEVICES", "list")
        leaf(group, "DEVICE_TYPES", "types")
        leaf(group, "CLAIM", "claim")
        leaf(group, "ROTATE", "rotate")
        CU.catalog_parser(
            group, "device posture", "fold a phone that folds: closed, half or open"
        )
        for name, text in (
            ("pause", "stop the device's processes where they are; memory is kept"),
            ("resume", "start a paused device's processes again where they stopped"),
        ):
            group.add_parser(name, help=text, **ex(f"frostline device {name}"))
        import frostline_posture as POSTURE

        POSTURE.add_appearance_parser(group, legacy_examples, duration)
        link = group.add_parser(
            "open-url",
            help="open a URL on the selected device and capture a fresh presentation",
            **ex("frostline device open-url 'myapp://fixture/list'"),
        )
        link.add_argument("url", help="the URL to open (a custom scheme or https)")
        link.add_argument(
            "--wait",
            metavar="S",
            help="wait up to S s (0.1-20; default 4) for a new frame",
        )
        link.add_argument("--inline-png", action="store_true", help=argparse.SUPPRESS)
        link.add_argument(
            "--no-universal",
            action="store_true",
            help="open an https link in Safari even when the app claims its domain (applinks:)",
        )
        clip = group.add_parser(
            "clipboard",
            help="read the device's clipboard, or put text on it",
            **ex(
                "frostline device clipboard",
                "frostline device clipboard --set 'https://example.com/invite/42'",
                "printf '%s\\n' \"$CODE\" | frostline device clipboard --set -",
            ),
        )
        clip.add_argument(
            "--set",
            metavar="TEXT",
            help="put TEXT on the clipboard instead of reading it (- reads one line from stdin; '' empties it)",
        )
        push = group.add_parser(
            "push",
            help="deliver a simulated push notification to the app that is up",
            **ex("frostline device push org.example.app payload.json"),
        )
        push.add_argument("bundle", help="the bundle id of the app that is up")
        push.add_argument("payload", nargs="?", help="an APNs JSON file, or -")
        push.add_argument(
            "--payload-text",
            metavar="TEXT",
            help="the payload, inline (it is in the command line, which other users of the box may see: use a file or - for "
            "anything private)",
        )
        push.add_argument(
            "--wait",
            metavar="S",
            help="for an aps.content-available push, wait up to S s (0.1-30; default 10) for the app's completion handler",
        )
        privacy = group.add_parser(
            "privacy",
            help="grant, revoke or reset a privacy permission of the app that is up",
            **ex(
                "frostline device privacy grant org.example.app camera",
                "frostline device privacy reset org.example.app all",
            ),
        )
        privacy.add_argument(
            "change",
            choices=PRIVACY_ACTIONS,
            help="grant (allowed), revoke (denied) or reset (not determined: the app asks again)",
        )
        privacy.add_argument("bundle", help="the bundle id of the app that is up")
        privacy.add_argument(
            "service",
            choices=PRIVACY_SERVICES,
            help="the permission, or all: " + ", ".join(PRIVACY_SERVICES[1:]),
        )
        CU.catalog_parser(
            group,
            "device face-id",
            "enroll a face, or answer an app that asks for Face ID",
        )
        CU.catalog_parser(
            group,
            "device profile",
            "which of the app's functions use the CPU, and what held its main thread up",
        )
        CU.catalog_parser(
            group,
            "device memory",
            "what the app lost in memory, what stays behind, and who holds an object",
        )
        CU.catalog_parser(
            group,
            "device background-task",
            "run a background task of the app now, or list those it registered",
        )
        CU.catalog_parser(
            group,
            "device web",
            "the page in the app's web view: run a script in it, or read its console",
        )
        CU.catalog_parser(
            group,
            "device haptics",
            "what a person would have felt: the app's taps, ticks and vibrations",
        )
        CU.catalog_parser(
            group,
            "device at",
            "what the variables hold when the app comes by a line of its source",
        )
        CU.catalog_parser(
            group,
            "device location",
            "set, route or clear the device's simulated location",
        )
        CU.catalog_parser(
            group,
            "device keyboard",
            "enable or disable a third-party keyboard (a keyboard extension of an app this session ran), or list them",
        )
        CU.catalog_parser(
            group,
            "device accessibility",
            "set the text size, the contrast and the motion",
        )
        CU.catalog_parser(group, "device media", "add photos, videos and contacts")
        group.add_parser(
            "shake",
            help="shake the device (UIKit's shake motion)",
            **ex("frostline device shake   (a development build opens its dev menu)"),
        )
        CU.catalog_parser(
            group,
            "device motion",
            "hold the device at an attitude, or move it, for the app's motion sensors",
        )
        CU.catalog_parser(
            group,
            "device camera",
            "show the app's camera a picture, a QR code or a test pattern",
        )
        CU.catalog_parser(
            group,
            "device bluetooth",
            "give the device a Bluetooth LE radio with virtual peripherals",
        )
        CU.catalog_parser(
            group,
            "device conditions",
            "slow the network or the CPU down, or cut the network",
        )
        home = group.add_parser(
            "home",
            help="send the app to the background, as the Home button does (--for S brings it back)",
            **ex(
                "frostline device home   (the app goes to the background; device foreground brings it back)",
                "frostline device home --for 3   (background, then foreground after 3 s)",
            ),
        )
        home.add_argument(
            "--for",
            dest="seconds",
            type=float,
            metavar="SECONDS",
            help="bring the app back after SECONDS (at most 120) and wait for its next frame",
        )
        group.add_parser(
            "foreground",
            help="bring the app back from device home",
            **ex("frostline device foreground   (after device home)"),
        )
        group.add_parser(
            "lock",
            help="lock the device, as the side button does (device unlock ends it)",
            **ex(
                "frostline device lock   (the app sees the device lock; device unlock brings it back)"
            ),
        )
        group.add_parser(
            "unlock",
            help="unlock the device after device lock",
            **ex("frostline device unlock   (after device lock)"),
        )
        CU.catalog_parser(
            group,
            "device hold",
            "hold the device for a person: an agent's calls that change it fail with person-driving",
        )
        CU.catalog_parser(
            group,
            "device release",
            "end device hold; --note-stdin answers the agent's open ask",
        )
        CU.catalog_parser(
            group,
            "device ask",
            "ask a person for help on the device (device list shows the need)",
        )
        import frostline_exec as EXEC

        EXEC.spawn_grammar(
            group.add_parser(
                "spawn",
                help=EXEC.SPAWN_SUMMARY,
                description=EXEC.SPAWN_SUMMARY,
                **ex(
                    "frostline device spawn -- /usr/bin/xmllint --version",
                    'frostline device spawn --same-path build/tools -- "$PWD/build/tools/mytool" --version',
                ),
            )
        )
        trust = group.add_parser(
            "trust",
            help="trust a root certificate on every later launch of the selected device (an admin)",
            **ex(
                "frostline device trust lab-ca.pem   trust a local CA (PEM or DER) on this device's later launches"
            ),
        )
        trust.add_argument("certificate", help="a certificate file (PEM or DER)")
        untrust = group.add_parser(
            "untrust",
            help="stop trusting a root certificate on later launches of the selected device (an admin)",
            **ex(
                "frostline device untrust 8ddf7ef4   the root whose sha256 starts with these hex digits (`frostline status` lists them)",
                "frostline device untrust lab-ca.pem",
                "frostline device untrust --all",
            ),
        )
        untrust.add_argument(
            "certificate",
            nargs="?",
            help="a certificate file, or 8+ hex digits of its sha256",
        )
        untrust.add_argument(
            "--all", action="store_true", help="every root added to this device"
        )
    registered("GC")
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
    registered("LOOK")
    registered("TAP")
    if wanted("_ocr"):
        oc = sub.add_parser(
            "_ocr",
            help=argparse.SUPPRESS,
        )  # hidden: the scoreboard's ready_text reads visible text with it
        oc.add_argument("--text", help="only the places showing this text")
        oc.add_argument("--contains", action="store_true")
    registered("GESTURE")
    registered("SWIPE")
    registered("RECORD")
    if wanted("frame"):
        import frostline_frame as FRAME

        FRAME.add_parsers(sub, legacy_examples, command=command)

    registered("TYPE")
    registered("KEY")
    registered("LOGS")
    registered("WAIT")
    registered("RUN")
    add_input_options(sub.choices)
    registered("EXPECT")
    registered("DOCTOR")
    registered("REPORT")
    registered("AUTOPSY")
    registered("SHOT")
    registered("BLOB")
    registered("SESSION")
    registered("ENROLL")
    registered("EVIDENCE")
    registered("RELAUNCH")
    registered("FORK")
    if wanted("_scrub"):
        sub.add_parser(
            "_scrub"
        )  # lab 4 L4-0151 (hidden): the scoreboard's secret scrub of this state's own run dirs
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
        )  # canon4.34 (hidden): remove cached resource views no installed kit uses (frostline_views.py)
        vg.add_argument("--dry-run", action="store_true")
    if wanted("_cache-kick"):
        ck = sub.add_parser(
            "_cache-kick"
        )  # canon4.24 (hidden): setup on an already set-up state starts the shared-cache build; --after-down: what follows a clean stop; --retention: a launch's retention pass; --build: the build a cache-ready wait found missing
        ck.add_argument("--app", default=None)
        for flag in ("--after-down", "--retention", "--build", "--order-due"):
            ck.add_argument(flag, action="store_true")
    # (hidden) the warm pool's refill: the core's own step after a down asked for it
    if wanted("_pool-refill"):
        sub.add_parser("_pool-refill").add_argument("token")
    if wanted("_warm-app"):
        wa = sub.add_parser(
            "_warm-app"
        )  # (hidden): what `add` leaves to the launch machinery once the Go core filed an app: the warm-up launch, the LS prep
        wa.add_argument("--app", required=True)
        wa.add_argument("--name", required=True)
        wa.add_argument("--bundle-id", default=None)
        wa.add_argument("--no-warm", action="store_true")
        wa.add_argument("--own-localhost", action="store_true")
    if wanted("_runtime"):
        rt = sub.add_parser(
            "_runtime"
        )  # (core-only): the Go core's one way into the runtime (ports.Runtime): one typed request on standard input, one answer. See frostline_commands/lifecycle.py `serve`
        rt.add_argument("serves", choices=["up", "relaunch", "state", "device"])
    if wanted("_record-capture"):
        rc = sub.add_parser(
            "_record-capture"
        )  # (core-only): the capture of `record`, one phase per process, asked by the Go verb (service/verbs/lifecycle/record.go) once it has judged the words
        rc.add_argument("phase", choices=["start", "run"])
        rc.add_argument("--argv", required=True)
    if wanted("_test-step"):
        ts = sub.add_parser(
            "_test-step"
        )  # (core-only): the XCTest runner behind `frostline test`, one phase per process, asked by the Go verb (service/verbs/lifecycle/test.go)
        ts.add_argument("phase", choices=["check", "list", "run", "headless", "spawn"])
        ts.add_argument("--argv", required=True)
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
    # verbs.json `front` arguments are the Go front's (frostline_cliux.front_args): before the global --deadline
    CU.front_args(sub)
    # tooling lane: every verb takes --timeout. A path verb takes it itself (`device list --deadline 2`), not the word that introduces it.
    parents = {"app", "state", "device", "net", "artifacts"}
    G.add_timeouts(
        {name: parser for name, parser in sub.choices.items() if name not in parents}
    )
    for parent in parents & set(sub.choices):
        group = next(
            x
            for x in sub.choices[parent]._actions
            if isinstance(x, argparse._SubParsersAction)
        )
        G.add_timeouts(
            {f"{parent} {name}": leaf for name, leaf in group.choices.items()}
        )
    public_help(p)
    CU.fill_examples(p)  # tooling lane r3: every verb has an example
    return p


# lab 4 L4-0189 (dogfood 4.34 #10): help text carried where each option came from ("lab 3 v62: ...", "(lab 4 L4-0109)",
# "canon4.24: ..."). Users see the option, not the provenance: it is stripped from every description, epilog and option help
# when the parser is built (the source comments keep it). PROVENANCE is the shape test_public_help checks for.
PROVENANCE = r"(?:lab ?\d(?: (?:v\d+|t\d+|C\d+|P\d+|glass phase \w+))?(?: L\d-\d{4})?|L\d-\d{4}|canon ?4\.\d+(?:\.\d+)?(?: r\d+)?(?: lab bisect)?|devx DX-\d{4})"
_PROV_LEAD = re.compile(
    r"^(?:" + PROVENANCE + r"(?:, ?" + PROVENANCE + r")*)(?: \([^)]*\))?: "
)
_PROV_PAREN = re.compile(r" ?\((?:" + PROVENANCE + r")(?:[;,] ?[^)]*)?\)")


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
