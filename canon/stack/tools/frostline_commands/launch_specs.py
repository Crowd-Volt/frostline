"""Command declarations of a start: up and relaunch. The core reads one of them in a new process at each start of an app, and
a declaration costs its process half a millisecond."""

import argparse
from dataclasses import dataclass

import frostline_human as H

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

QUEUE_HELP = "wait in line up to S seconds (default 600, at most 1800) and start then, instead of being refused busy or full at once: while a phone without a name has the whole machine (or this one has none and others run), while the box is at its CPU knee or start pace (an up without --queue waits 600 s there too), and on a team box whose device slots are full; members take turns, the reply says your place, and leaving (`frostline down`, or the up that waits ending) gives the place up. Put it after APP"  # up --queue (ARBITER.md "The queue")
STATE_HELP = "start at one state of an earlier flow run, RUN:STATE (STATE: a state the flow declares, or a step number): a paused copy of it is resumed, else the run's flow replays to it; the answer's reached says which, and how long it took"  # up --state: Go serves it (service/verbs/lifecycle/upstate.go); this is its grammar
SLEEP_IDLE_HELP = "let the device sleep once S seconds (1 to 3600) pass without a call, and wake it with the next one: it then uses no CPU while an agent thinks, and its app stands still meanwhile. A script, a recording, a page that shows it, a person who holds it, an open port forward or an app that loads its code from a development server keeps it awake, and so do the first 45 seconds after its start. 0: never (the default). Given to a device that is up, it sets it there. FROSTLINE_SLEEP_IDLE sets it for each up that does not say"  # up --sleep-idle: Go serves it (service/sleep.go); this is its grammar
PAUSED_HELP = "with --state: leave the device paused at the state, a copy a later up --state RUN:STATE resumes (in place of a replay)"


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
        help="deprecated: to see or film every frame, use `frostline frame step N --scale native --out DIR` on any running device. "
        "Runs the device clocks at 1/N (2..1000); still needed for record --slowmo",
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
        help="the iOS runtime the device runs, by version (27.2, early) or setup key: one that frostline setup --runtime VERSION set up (frostline setup --list); default: the kit's default runtime",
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
        help="how a phone that folds starts (--device-type iphone-duo): closed, on the outer screen, or half or open, on the inner one; `frostline device posture` folds it while the app runs",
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
    date: str | None = flag(
        None,
        "--date",
        metavar="DATE",
        help='start the phone on another date: 2027-12-31, "2027-12-31 23:58" in the phone\'s time zone, or +3d (m, h, d, w; earlier is --date=-3d). Its clock runs on from there, for the app, iOS and the status bar. This launch only; servers and their certificates keep the real date, so an https call can fail on a date far away',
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
        help="give the app a localhost of its own: it reaches no server of this machine (databases, dev servers, debug ports), only what frostline net forward PORT --localhost opens to it; it sees only the few folders of this machine that it needs, another machine name, and none of this machine's processes (this launch only; for every launch of your account, and the only way for frostline test: touch ~/.config/frostline/own-localhost; default: localhost is this machine, as in Apple's simulator)",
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
    sleep_idle: int | None = flag(
        None, "--sleep-idle", metavar="S", convert=int, help=SLEEP_IDLE_HELP
    )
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
