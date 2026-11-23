"""Declaration and handler for frostline up."""

from dataclasses import dataclass

import frostline_human as H

from .host import Host
from .schema import CodeMode, Command, Converter, Result, Route, Visibility, flag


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
        help="device profile (default warm, or FROSTLINE_DEVICE_PROFILE): warm starts the keyboard, document picker and share services in the background after the first screen; lean leaves them to their first use: about 70 MiB less per idle device (two more idle devices on one host), a slower first keyboard (0.25 s), picker (1.3 s) and share sheet (1.4 s); one shown in the first seconds can time out. Location services stay warm in both",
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
    framestats: bool = flag(
        False,
        "--framestats",
        action="store_true",
        help="an app that draws with Metal (games, Flutter, maps) logs its own frame statistics, so `frostline stats` can report the app's frame rate; one log line every 30 frames",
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
    metro: bool = flag(
        False,
        "--metro",
        action="store_true",
        help="React Native dev client (reload kind: metro): use the app’s stored Metro URL, or 127.0.0.1:8081 if none is stored",
        visibility=Visibility.ADVANCED,
    )
    metro_url: str | None = flag(
        None,
        "--metro-url",
        help="React Native dev client (reload kind: metro): your Metro at HOST:PORT, any port (Metro on your laptop: the ADDRESS:PORT that `frostline forward PORT` prints). The launch result and status say whether it answers",
        visibility=Visibility.ADVANCED,
    )
    metro_bundle_sha256: str | None = flag(
        None,
        "--metro-bundle-sha256",
        help="refuse the launch unless Metro serves this JS bundle",
        visibility=Visibility.ADVANCED,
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
        help="one more launch argument: the secret NAME's value, in order with --app-arg (repeatable; prefer --secret-env: arguments show in the host's process list)",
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
        help="a device kept for `frostline exec` (build tools): Settings unless you name an app, no session bound (24 h cap); it ends after --idle without an exec call",
    )
    idle: str | None = flag(
        None,
        "--idle",
        help="with --exec-host: end the device after this long without an exec call (default 30m; e.g. 2h)",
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
    project_origin: str | None = flag(
        None, "--project-origin", visibility=Visibility.HIDDEN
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


def run(args: UpArgs, host: Host) -> Result:
    from argparse import Namespace
    from dataclasses import fields

    values = {item.name: getattr(args, item.name) for item in fields(args)}
    from . import up_effects

    return up_effects.execute(
        Namespace(
            **{
                name: list(value) if isinstance(value, tuple) else value
                for name, value in values.items()
            }
        ),
        host,
    )


COMMAND = Command[UpArgs, Host, Result](
    name="up",
    args_type=UpArgs,
    handler=run,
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
                "--metro": "F",
                "--no-wait": "F",
                "--app": "PI",
                "--app-arg": "L+",
                "--framestats": "F",
                "--metro-url": "T",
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
            "human": "frostline_human.RENDER.up.r_up",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 300,
                "control_lease": False,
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
